"""
Topological Sort - Unit execution order with recycle edge handling.

This module provides topological sorting for flowsheet units while properly
handling recycle streams (back-edges) that would otherwise create cycles.

Usage:
    from utils.topo_sort import (
        topological_sort,
        detect_recycle_streams,
        validate_flowsheet_connectivity,
    )

    # Sort units with explicit recycles
    result = topological_sort(units, connections, recycle_stream_ids={"RAS"})
    print(result.unit_order)  # ['A1', 'O1', 'MBR', 'SP']

    # Auto-detect recycles
    recycles = detect_recycle_streams(units, connections)
"""
from typing import Dict, List, Set, Tuple, Optional
from dataclasses import dataclass, field
from collections import defaultdict, deque
import logging
from qsdsan_engine_mcp.utils.pipe_parser import parse_port_notation, extract_unit_ids, is_tuple_notation, parse_tuple_notation
from qsdsan_engine_mcp.utils.flowsheet_refs import find_named_output_producer
logger = logging.getLogger(__name__)

@dataclass
class TopoSortResult:
    """
    Result of topological sort.

    Attributes:
        unit_order: Execution order of units
        recycle_edges: Edges excluded from sort (back-edges)
        has_non_recycle_cycle: True if invalid cycle detected
        warnings: Any warnings generated during sort
    """
    unit_order: List[str]
    recycle_edges: List[Tuple[str, str]] = field(default_factory=list)
    has_non_recycle_cycle: bool = False
    warnings: List[str] = field(default_factory=list)

def _process_input_dependency(input_ref: str, unit_id: str, recycle_stream_ids: Set[str], adjacency: Dict[str, Set[str]], recycle_edges: List[Tuple[str, str]], units: Dict[str, any]) -> None:
    """
    Process a single input reference for dependency tracking.

    Args:
        input_ref: Port notation string (not tuple notation)
        unit_id: Current unit being processed
        recycle_stream_ids: Set of stream IDs known to be recycles
        adjacency: Adjacency dict to update
        recycle_edges: Recycle edge list to update
        units: Dict of unit_id -> UnitConfig
    """
    try:
        ref = parse_port_notation(input_ref)
        if ref.port_type == 'stream':
            producer = find_named_output_producer(units, ref.unit_id)
            if not producer:
                return
            source_unit = producer[0]
        else:
            source_unit = ref.unit_id
        if input_ref in recycle_stream_ids or _is_recycle_edge(source_unit, unit_id, recycle_stream_ids, units, input_ref=input_ref):
            recycle_edges.append((source_unit, unit_id))
        else:
            adjacency[source_unit].add(unit_id)
    except ValueError:
        pass

def _build_dependency_graph(units: Dict[str, any], connections: List[any], recycle_stream_ids: Set[str]) -> Tuple[Dict[str, Set[str]], List[Tuple[str, str]]]:
    """
    Build adjacency list from units and connections.

    Returns:
        Tuple of (adjacency_list, recycle_edges)
        adjacency_list: Dict of unit_id -> set of downstream unit_ids
        recycle_edges: List of (from_unit, to_unit) recycle edges
    """
    adjacency: Dict[str, Set[str]] = defaultdict(set)
    recycle_edges: List[Tuple[str, str]] = []
    for unit_id in units:
        if unit_id not in adjacency:
            adjacency[unit_id] = set()
    for unit_id, config in units.items():
        for input_ref in config.inputs:
            if is_tuple_notation(input_ref):
                port_strs = parse_tuple_notation(input_ref)
                for port_str in port_strs:
                    _process_input_dependency(port_str, unit_id, recycle_stream_ids, adjacency, recycle_edges, units)
            else:
                _process_input_dependency(input_ref, unit_id, recycle_stream_ids, adjacency, recycle_edges, units)
    for conn in connections:
        try:
            from_ref = parse_port_notation(conn.from_port)
            if from_ref.port_type == 'direct' and from_ref.target_unit_id:
                from_unit = from_ref.unit_id
                to_unit = from_ref.target_unit_id
                is_recycle = conn.stream_id in recycle_stream_ids if conn.stream_id else False
                if is_recycle:
                    recycle_edges.append((from_unit, to_unit))
                else:
                    adjacency[from_unit].add(to_unit)
                continue
            to_ref = parse_port_notation(conn.to_port)
            from_unit = from_ref.unit_id if from_ref.port_type != 'stream' else None
            to_unit = to_ref.unit_id if to_ref.port_type != 'stream' else None
            if from_unit and to_unit:
                is_recycle = conn.stream_id in recycle_stream_ids if conn.stream_id else False
                if is_recycle:
                    recycle_edges.append((from_unit, to_unit))
                else:
                    adjacency[from_unit].add(to_unit)
        except ValueError:
            pass
    return (dict(adjacency), recycle_edges)

def _is_recycle_edge(from_unit: str, to_unit: str, recycle_stream_ids: Set[str], units: Dict[str, any], input_ref: str=None) -> bool:
    """
    Check if a SPECIFIC edge is a recycle edge.

    This is a strict check - only marks an edge as recycle if:
    1. The specific input_ref matches a recycle stream ID, OR
    2. The input notation explicitly references the from_unit and is in recycle_stream_ids

    Does NOT mark edges just because the target unit happens to have ANY recycle input.

    Args:
        from_unit: Source unit ID
        to_unit: Destination unit ID
        recycle_stream_ids: Set of stream IDs known to be recycles
        units: Dict of unit_id -> UnitConfig
        input_ref: The specific input reference being checked

    Returns:
        True only if this specific edge is a recycle
    """
    if input_ref and input_ref in recycle_stream_ids:
        return True
    if to_unit in units:
        to_config = units[to_unit]
        for inp in to_config.inputs:
            if inp in recycle_stream_ids:
                try:
                    ref = parse_port_notation(inp)
                    if ref.port_type != 'stream' and ref.unit_id == from_unit:
                        return True
                except ValueError:
                    pass
    return False

def topological_sort(units: Dict[str, any], connections: List[any], recycle_stream_ids: Optional[Set[str]]=None, manual_order: Optional[List[str]]=None, fail_on_cycle: bool=True) -> TopoSortResult:
    """
    Topological sort of units with recycle handling.

    Algorithm:
    1. Build dependency graph from units and connections
    2. Mark edges involving recycle_stream_ids as "recycle edges"
    3. Exclude recycle edges from cycle detection
    4. Perform Kahn's algorithm on remaining DAG
    5. Return execution order

    Args:
        units: Dict of unit_id -> UnitConfig
        connections: List of ConnectionConfig
        recycle_stream_ids: Stream IDs known to be recycles
        manual_order: If provided, validate and use this order instead
        fail_on_cycle: If True (default), raise ValueError on non-recycle cycles.
                       If False, add cycle units at end with warning.

    Returns:
        TopoSortResult with unit order and detected recycle edges

    Raises:
        ValueError: If fail_on_cycle=True and non-recycle cycle is detected

    Example:
        # MLE flowsheet: A1 -> O1 -> MBR -> SP
        #                ^___________RAS__|
        result = topological_sort(units, connections, {"RAS"})
        # result.unit_order = ["A1", "O1", "MBR", "SP"]
        # result.recycle_edges = [("SP", "A1")]
    """
    if recycle_stream_ids is None:
        recycle_stream_ids = set()
    warnings = []
    if manual_order is not None:
        unit_ids = set(units.keys())
        manual_set = set(manual_order)
        missing = unit_ids - manual_set
        extra = manual_set - unit_ids
        if missing:
            warnings.append(f'Manual order missing units: {missing}')
        if extra:
            warnings.append(f'Manual order has unknown units: {extra}')
        order = list(manual_order)
        for uid in units:
            if uid not in manual_set:
                order.append(uid)
        return TopoSortResult(unit_order=order, recycle_edges=[], has_non_recycle_cycle=False, warnings=warnings)
    adjacency, recycle_edges = _build_dependency_graph(units, connections, recycle_stream_ids)
    in_degree: Dict[str, int] = {uid: 0 for uid in units}
    for from_unit, downstream in adjacency.items():
        for to_unit in downstream:
            if to_unit in in_degree:
                in_degree[to_unit] += 1
    queue = deque()
    for uid, degree in in_degree.items():
        if degree == 0:
            queue.append(uid)
    order = []
    while queue:
        unit_id = queue.popleft()
        order.append(unit_id)
        for downstream in adjacency.get(unit_id, []):
            if downstream in in_degree:
                in_degree[downstream] -= 1
                if in_degree[downstream] == 0:
                    queue.append(downstream)
    has_cycle = len(order) != len(units)
    if has_cycle:
        remaining = [uid for uid in units if uid not in order]
        if fail_on_cycle:
            raise ValueError(f'Non-recycle cycle detected involving units: {remaining}. Add these streams to recycle_stream_ids or fix connections.')
        warnings.append(f'Non-recycle cycle detected involving units: {remaining}. Check connections or add to recycle_stream_ids.')
        order.extend(remaining)
    return TopoSortResult(unit_order=order, recycle_edges=recycle_edges, has_non_recycle_cycle=has_cycle, warnings=warnings)

def detect_recycle_streams(units: Dict[str, any], connections: List[any]) -> Set[str]:
    """
    Auto-detect potential recycle streams by finding back-edges.

    Uses DFS to find edges that point to already-visited nodes.
    These are candidates for recycle streams.

    Args:
        units: Dict of unit_id -> UnitConfig
        connections: List of ConnectionConfig

    Returns:
        Set of stream IDs that appear to be recycles
    """
    adjacency: Dict[str, Set[str]] = defaultdict(set)
    for unit_id, config in units.items():
        for input_ref in config.inputs:
            try:
                ref = parse_port_notation(input_ref)
                if ref.port_type == 'stream':
                    producer = find_named_output_producer(units, ref.unit_id)
                    if producer:
                        adjacency[producer[0]].add(unit_id)
                else:
                    adjacency[ref.unit_id].add(unit_id)
            except ValueError:
                pass
    for conn in connections:
        try:
            from_ref = parse_port_notation(conn.from_port)
            if conn.to_port is None:
                if from_ref.port_type == 'direct' and from_ref.target_unit_id:
                    adjacency[from_ref.unit_id].add(from_ref.target_unit_id)
                continue
            to_ref = parse_port_notation(conn.to_port)
            if from_ref.port_type != 'stream' and to_ref.port_type != 'stream':
                adjacency[from_ref.unit_id].add(to_ref.unit_id)
        except ValueError:
            pass
    visited = set()
    rec_stack = set()
    path: List[str] = []
    back_edges: Set[Tuple[str, str]] = set()
    cycles: Dict[Tuple[str, str], List[str]] = {}

    def dfs(node: str):
        visited.add(node)
        rec_stack.add(node)
        path.append(node)
        for neighbor in sorted(adjacency.get(node, [])):
            if neighbor in rec_stack:
                back_edges.add((node, neighbor))
                cycles.setdefault((node, neighbor), path[path.index(neighbor):] + [neighbor])
            elif neighbor not in visited:
                dfs(neighbor)
        rec_stack.remove(node)
        path.pop()
    for unit_id in units:
        if unit_id not in visited:
            dfs(unit_id)
    recycle_streams = set()
    for from_unit, to_unit in back_edges:
        edge_matched = False
        for conn in connections:
            try:
                from_ref = parse_port_notation(conn.from_port)
                if conn.to_port is None:
                    if from_ref.port_type == 'direct' and from_ref.unit_id == from_unit and (from_ref.target_unit_id == to_unit) and conn.stream_id:
                        recycle_streams.add(conn.stream_id)
                        edge_matched = True
                    continue
                to_ref = parse_port_notation(conn.to_port)
                if from_ref.unit_id == from_unit and to_ref.unit_id == to_unit and conn.stream_id:
                    recycle_streams.add(conn.stream_id)
                    edge_matched = True
            except ValueError:
                pass
        if not edge_matched and to_unit in units:
            for inp in units[to_unit].inputs:
                if '-' not in inp:
                    recycle_streams.add(inp)
                    edge_matched = True
        if not edge_matched:
            named = _named_stream_on_cycle(cycles.get((from_unit, to_unit)) or [], units, connections)
            if named:
                recycle_streams.add(named)
            else:
                logger.warning('recycle back-edge %s -> %s carries no named stream anywhere on its cycle; name a stream on it (connect_units stream_id) or pass recycle_stream_ids', from_unit, to_unit)
    logger.info(f'Detected {len(back_edges)} back-edges, {len(recycle_streams)} recycle streams')
    return recycle_streams
RECYCLE_CYCLE_WALK_RULE = 'detect_recycle_streams tears a back edge that carries no named stream on the nearest named stream of its own cycle, walking back from the back edge (utils.topo_sort._named_stream_on_cycle)'

def _named_stream_on_cycle(cycle: List[str], units: Dict[str, any], connections: List[any]) -> Optional[str]:
    """RECYCLE_CYCLE_WALK_RULE: ``cycle`` is [v, ..., u, v] for the back edge u -> v; return the name of the stream on
    the cycle edge nearest the back edge, walking back (u's own inflow first), or None."""
    edges = list(zip(cycle[:-1], cycle[1:]))[:-1]
    for source, target in reversed(edges):
        for inp in getattr(units.get(target), 'inputs', None) or []:
            try:
                ref = parse_port_notation(inp)
            except ValueError:
                continue
            if ref.port_type == 'stream':
                producer = find_named_output_producer(units, ref.unit_id)
                if producer and producer[0] == source:
                    return inp
        for conn in connections:
            if not getattr(conn, 'stream_id', None) or conn.to_port is None:
                continue
            try:
                from_ref, to_ref = (parse_port_notation(conn.from_port), parse_port_notation(conn.to_port))
            except ValueError:
                continue
            if from_ref.unit_id == source and to_ref.unit_id == target:
                return conn.stream_id
    return None

def validate_flowsheet_connectivity(units: Dict[str, any], streams: Dict[str, any], connections: List[any]) -> Tuple[List[str], List[str]]:
    """
    Validate flowsheet connectivity.

    Checks:
    - All units are connected
    - All streams are used
    - No dangling references

    Args:
        units: Dict of unit_id -> UnitConfig
        streams: Dict of stream_id -> StreamConfig
        connections: List of ConnectionConfig

    Returns:
        Tuple of (errors, warnings)
    """
    errors = []
    warnings = []
    referenced_units = set()
    referenced_streams = set()

    def _process_port_ref(port_str: str, context: str):
        try:
            ref = parse_port_notation(port_str)
            if ref.port_type == 'stream':
                producer = find_named_output_producer(units, ref.unit_id)
                if producer:
                    referenced_units.add(producer[0])
                else:
                    referenced_streams.add(ref.unit_id)
            else:
                referenced_units.add(ref.unit_id)
                if ref.port_type == 'direct' and ref.target_unit_id:
                    referenced_units.add(ref.target_unit_id)
        except ValueError as e:
            errors.append(f'{context}: {e}')
    for unit_id, config in units.items():
        for input_ref in config.inputs:
            if is_tuple_notation(input_ref):
                port_strs = parse_tuple_notation(input_ref)
                for port_str in port_strs:
                    _process_port_ref(port_str, f"Unit '{unit_id}' has invalid input '{port_str}' in tuple")
            else:
                _process_port_ref(input_ref, f"Unit '{unit_id}' has invalid input '{input_ref}'")
    for conn in connections:
        try:
            from_ref = parse_port_notation(conn.from_port)
            if from_ref.port_type != 'stream':
                referenced_units.add(from_ref.unit_id)
            if from_ref.port_type == 'direct' and from_ref.target_unit_id:
                referenced_units.add(from_ref.target_unit_id)
        except ValueError as e:
            errors.append(f"Invalid connection from '{conn.from_port}': {e}")
        if conn.to_port is not None:
            try:
                to_ref = parse_port_notation(conn.to_port)
                if to_ref.port_type != 'stream':
                    referenced_units.add(to_ref.unit_id)
            except ValueError as e:
                errors.append(f"Invalid connection to '{conn.to_port}': {e}")
    for ref_unit in referenced_units:
        if ref_unit not in units:
            errors.append(f"Referenced unit '{ref_unit}' not found in session")
    for ref_stream in referenced_streams:
        if ref_stream not in streams:
            warnings.append(f"Referenced stream '{ref_stream}' not found in session. Ensure it's created or is a recycle stream.")
    unused_streams = set(streams.keys()) - referenced_streams
    for stream_id in unused_streams:
        if streams[stream_id].stream_type != 'recycle':
            warnings.append(f"Stream '{stream_id}' is not used by any unit")
    for unit_id, config in units.items():
        if not config.inputs:
            warnings.append(f"Unit '{unit_id}' has no inputs. Ensure this is intentional (source unit).")
    return (errors, warnings)

def detect_cycles(units: Dict[str, any], connections: List[any], existing_recycles: Set[str]=None) -> List[Dict[str, any]]:
    """
    Detect cycles in the flowsheet graph.

    Args:
        units: Dict of unit_id -> UnitConfig
        connections: List of ConnectionConfig
        existing_recycles: Set of stream IDs already marked as recycles (to exclude)

    Returns:
        List of cycle info dicts with path and suggested recycle point
    """
    if existing_recycles is None:
        existing_recycles = set()
    unit_graph = {unit_id: [] for unit_id in units}
    for unit_id, config in units.items():
        for input_ref in config.inputs:
            if '-' in input_ref:
                parts = input_ref.split('-')
                source_unit = parts[0]
                if source_unit in units and unit_id not in unit_graph.get(source_unit, []):
                    unit_graph[source_unit].append(unit_id)
    for conn in connections:
        if conn.stream_id and conn.stream_id in existing_recycles:
            continue
        from_port = conn.from_port
        to_port = conn.to_port
        from_unit = from_port.split('-')[0] if from_port else None
        to_unit = to_port.split('-')[-1] if to_port else None
        if from_unit in units and to_unit in units:
            if to_unit not in unit_graph.get(from_unit, []):
                unit_graph[from_unit].append(to_unit)
    cycles = []
    visited = set()
    rec_stack = []

    def dfs(node):
        if node in rec_stack:
            cycle_start = rec_stack.index(node)
            cycle = rec_stack[cycle_start:] + [node]
            cycles.append(cycle)
            return
        if node in visited:
            return
        visited.add(node)
        rec_stack.append(node)
        for neighbor in unit_graph.get(node, []):
            dfs(neighbor)
        rec_stack.pop()
    for node in unit_graph:
        dfs(node)
    results = []
    for cycle in cycles:
        if len(cycle) > 2:
            results.append({'cycle_path': cycle, 'length': len(cycle) - 1})
    return results
__all__ = ['TopoSortResult', 'topological_sort', 'detect_recycle_streams', 'validate_flowsheet_connectivity', 'detect_cycles']
