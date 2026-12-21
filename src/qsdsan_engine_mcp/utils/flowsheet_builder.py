"""
Flowsheet Builder - Compile and simulate QSDsan systems from session configurations.

This module provides the actual QSDsan system compilation and simulation logic
that builds WasteStream/SanUnit objects from session configurations.

Usage:
    from utils.flowsheet_builder import (
        compile_system,
        simulate_compiled_system,
    )

    # Compile session into QSDsan System
    system, build_info = compile_system(session)

    # Simulate the system
    results = simulate_compiled_system(system, duration_days=15, ...)
"""
from typing import Dict, List, Any, Mapping, Optional, Tuple, Set
from pathlib import Path
from dataclasses import dataclass, field
import datetime
import inspect
import json
import logging
import re
from qsdsan_engine_mcp.core.qsdsan_compat import ensure_biosteam_tictoc
from qsdsan_engine_mcp.core.conversions.qsdsan_stream import from_qsdsan_stream
from qsdsan_engine_mcp.core.contracts.stream_state import validate_concentration_bounds
from qsdsan_engine_mcp.core.model_registry import ASM1_COMPONENTS, ASM2D_COMPONENTS, MADM1_COMPONENTS, MASM2D_COMPONENTS
from qsdsan_engine_mcp.core.version import get_version_info
from qsdsan_engine_mcp.utils.session_startup import NITRIFICATION_EXTENSIONS_KEY, session_nitrification_extensions
from qsdsan_engine_mcp.utils.stream_roles import attach_stream_roles_to_system, derive_session_stream_roles, get_streams_by_role
logger = logging.getLogger(__name__)
ensure_biosteam_tictoc()
_ASM2D_COMPONENT_SET = set(ASM2D_COMPONENTS)
_ASM1_COMPONENT_SET = set(ASM1_COMPONENTS)
_MADM1_COMPONENT_SET = set(MADM1_COMPONENTS)
_MASM2D_COMPONENT_SET = set(MASM2D_COMPONENTS)
_MASM2D_UNIQUE = _MASM2D_COMPONENT_SET - _ASM2D_COMPONENT_SET
_MADM1_UNIQUE = _MADM1_COMPONENT_SET - _MASM2D_COMPONENT_SET
_MASM2D_2N_UNIQUE = frozenset({'S_NO2', 'X_AOB', 'X_NOB'})
_MASM2D_2N_N2O_UNIQUE = frozenset({'S_N2O', 'S_NH2OH', 'S_NO'})

def _compile_flowsheet_id(session_id: str, system_id: str) -> str:
    """Create a per-build flowsheet namespace to avoid registry collisions."""
    raw = f'qsdsan_engine_{session_id}_{system_id}'
    return re.sub('[^A-Za-z0-9_]+', '_', raw)

def _infer_stream_model_type(stream) -> str:
    component_ids = set(getattr(getattr(stream, 'components', None), 'IDs', ()) or ())
    if component_ids & _MADM1_UNIQUE:
        return 'mADM1'
    if component_ids & _MASM2D_2N_N2O_UNIQUE:
        return 'mASM2d2N_N2O'
    if component_ids & _MASM2D_2N_UNIQUE:
        return 'mASM2d2N'
    if component_ids & _MASM2D_UNIQUE:
        return 'mASM2d'
    if component_ids <= _ASM1_COMPONENT_SET and component_ids:
        return 'ASM1'
    if component_ids & _ASM2D_COMPONENT_SET:
        return 'ASM2d'
    return 'ASM2d'

@dataclass
class BuildInfo:
    """Information about a compiled system."""
    system_id: str
    unit_order: List[str]
    recycle_edges: List[Tuple[str, str]]
    streams_created: List[str]
    units_created: List[str]
    warnings: List[str]
    process_models: List[Dict[str, Any]] = field(default_factory=list)

def _apply_persisted_unit_initial_conditions(session: 'FlowsheetSession', unit_registry: Dict[str, 'SanUnit']) -> List[str]:
    """Apply per-unit startup concentrations saved on the session."""
    warnings: List[str] = []
    startup_metadata = getattr(session, 'startup_metadata', {}) or {}
    per_unit_init_conc = startup_metadata.get('per_unit_init_conc') or {}
    if not isinstance(per_unit_init_conc, dict):
        return warnings
    for unit_id, init_conc in per_unit_init_conc.items():
        if unit_id not in unit_registry:
            warnings.append(f"Startup state references unknown unit '{unit_id}'")
            continue
        if not isinstance(init_conc, dict) or not init_conc:
            continue
        unit = unit_registry[unit_id]
        setter = getattr(unit, 'set_init_conc', None)
        if not callable(setter):
            warnings.append(f"Unit '{unit_id}' does not support set_init_conc")
            continue
        try:
            setter(**init_conc)
        except Exception as exc:
            warnings.append(f"Failed to apply startup state to '{unit_id}': {exc}")
    per_unit_gas_init = startup_metadata.get('per_unit_gas_init_kmol_m3') or {}
    if isinstance(per_unit_gas_init, dict) and per_unit_gas_init:
        from qsdsan_engine_mcp.utils.state_checkpoint import apply_madm1_gas_seed
        for unit_id, gas_conc in per_unit_gas_init.items():
            if unit_id not in unit_registry:
                warnings.append(f"Gas startup state references unknown unit '{unit_id}'")
                continue
            if not isinstance(gas_conc, dict) or not gas_conc:
                continue
            try:
                report = apply_madm1_gas_seed(unit_registry[unit_id], gas_conc, strict=False)
                if report.get('warning'):
                    warnings.append(f"Gas startup state for '{unit_id}': {report['warning']}")
            except Exception as exc:
                warnings.append(f"Failed to apply gas startup state to '{unit_id}': {exc}")
    return warnings

def compile_system(session: 'FlowsheetSession', system_id: str, unit_order: Optional[List[str]]=None, recycle_stream_ids: Optional[Set[str]]=None, strict: bool=True) -> Tuple['System', BuildInfo]:
    """
    Compile a flowsheet session into a QSDsan System.

    This function:
    1. Creates thermo and components for each model type used
    2. Creates WasteStream objects from session.streams
    3. Creates SanUnit objects from session.units with process models
    4. Wires units together using pipe notation
    5. Creates recycle streams for deferred connections
    6. Builds the System with the specified unit order

    Supports mixed-model flowsheets (e.g., ASM2d + mADM1 with junctions).

    Args:
        session: FlowsheetSession with streams, units, and connections
        system_id: Name for the compiled system
        unit_order: Optional execution order. If None, uses topological sort.
        recycle_stream_ids: Stream IDs known to be recycles
        strict: If True (default), raise errors on connection failures and cycles.
                If False, add warnings but continue with best-effort compilation.

    Returns:
        Tuple of (System, BuildInfo)

    Raises:
        ValueError: If session is invalid or units/streams can't be created
        RuntimeError: If strict=True and connection wiring fails or non-recycle cycle detected
    """
    import qsdsan as qs
    from qsdsan import unit_operations as sanunits, WasteStream, System
    from qsdsan_engine_mcp.core.unit_registry import get_unit_spec
    from qsdsan_engine_mcp.utils.pipe_parser import parse_port_notation, resolve_port, is_tuple_notation, parse_tuple_notation
    from qsdsan_engine_mcp.utils.topo_sort import topological_sort
    warnings = []
    qs.main_flowsheet.set_flowsheet(_compile_flowsheet_id(session.session_id, system_id), new=True)
    qs.main_flowsheet.clear()
    model_components: Dict[str, Tuple] = {}

    def get_components_for_model(model: str):
        """Get or create components/thermo for a model type."""
        if model not in model_components:
            cmps, thermo = _get_model_components(model)
            model_components[model] = (cmps, thermo)
        return model_components[model]
    primary_model = session.primary_model_type
    cmps, thermo = get_components_for_model(primary_model)
    qs.set_thermo(cmps)
    stream_registry: Dict[str, WasteStream] = {}
    for stream_id, config in session.streams.items():
        try:
            stream_model = config.model_type or primary_model
            stream_cmps, _ = get_components_for_model(stream_model)
            qs.set_thermo(stream_cmps)
            stream = _create_waste_stream(stream_id, config, stream_cmps, stream_model)
            stream_registry[stream_id] = stream
            logger.debug(f"Created stream '{stream_id}' (model: {stream_model})")
        except Exception as e:
            raise ValueError(f"Failed to create stream '{stream_id}': {e}")
    qs.set_thermo(cmps)
    unit_registry: Dict[str, 'SanUnit'] = {}
    process_model_cache: Dict[Tuple[Any, ...], Any] = {}
    for unit_id, config in session.units.items():
        try:
            unit_model = config.model_type or primary_model
            unit_cmps, _ = get_components_for_model(unit_model)
            qs.set_thermo(unit_cmps)
            unit = _create_san_unit(unit_id, config, stream_registry, unit_registry, unit_cmps, unit_model, process_model_cache=process_model_cache, nitrification_extensions=session_nitrification_extensions(session, unit_id))
            unit_registry[unit_id] = unit
            logger.debug(f"Created unit '{unit_id}' ({config.unit_type}, model: {unit_model})")
        except Exception as e:
            raise ValueError(f"Failed to create unit '{unit_id}': {e}")
    warnings.extend(_apply_persisted_unit_initial_conditions(session, unit_registry))
    recycle_streams = []
    for conn in session.connections:
        try:
            _wire_connection(conn, unit_registry, stream_registry, recycle_streams)
            logger.debug(f'Wired connection {conn.from_port} -> {conn.to_port}')
        except Exception as e:
            if strict:
                raise RuntimeError(f'Connection {conn.from_port} -> {conn.to_port} failed: {e}') from e
            warnings.append(f'Connection {conn.from_port} -> {conn.to_port} failed: {e}')
    if unit_order is None:
        topo_result = topological_sort(session.units, session.connections, recycle_stream_ids=recycle_stream_ids or set(), fail_on_cycle=strict)
        unit_order = topo_result.unit_order
        recycle_edges = topo_result.recycle_edges
        warnings.extend(topo_result.warnings)
    else:
        recycle_edges = []
    path = [unit_registry[uid] for uid in unit_order if uid in unit_registry]
    system_recycles = []
    for stream_id in recycle_stream_ids or set():
        if stream_id in stream_registry:
            system_recycles.append(stream_registry[stream_id])
    system_recycles.extend(recycle_streams)
    system = System(system_id, path=path, recycle=system_recycles[0] if len(system_recycles) == 1 else system_recycles if system_recycles else None)
    attach_stream_roles_to_system(system, derive_session_stream_roles(session), extra_streams=stream_registry)
    from qsdsan_engine_mcp.utils.run_to_srt import record_seed_basis, session_seed_basis
    record_seed_basis(system, session_seed_basis(session))
    build_info = BuildInfo(system_id=system_id, unit_order=unit_order, recycle_edges=recycle_edges, streams_created=list(stream_registry.keys()), units_created=list(unit_registry.keys()), warnings=warnings, process_models=_process_model_kinetics(unit_registry.values()))
    return (system, build_info)
CLARIFIER_SLUDGE_OUTPUTS = {'FlatBottomCircularClarifier': [2, 1], 'IdealClarifier': [1], 'PrimaryClarifier': [1], 'PrimaryClarifierBSM2': [1]}
MBR_SLUDGE_OUTPUTS = {'CompletelyMixedMBR': [1], 'AnMBR': [1]}

def _detect_sludge_streams(system: 'System') -> List['WasteStream']:
    """
    Auto-detect sludge streams for biomass convergence tracking.

    Uses unit-specific output mapping (clarifiers, MBRs) and biomass-based
    ranking for accurate sludge stream identification.

    Parameters
    ----------
    system : System
        QSDsan System with units configured

    Returns
    -------
    List[WasteStream]
        Detected sludge streams ranked by biomass mass flow

    Notes
    -----
    Detection priority:
    1. Unit-specific sludge outputs (clarifiers outs[2]/[1], MBR outs[1])
    2. Name-based matching ("was", "sludge", "waste_sludge")
    3. Terminal stream with highest biomass (data-driven fallback)

    Excludes internal recycles (RAS, IR) from results.
    """
    candidates = []
    role_candidates = get_streams_by_role(system, 'was', 'sludge', exclude_roles=('ras', 'internal_recycle', 'sludge_return'))
    if role_candidates:
        return _rank_and_dedupe_by_biomass(role_candidates)
    for unit in system.units:
        unit_type = type(unit).__name__
        if unit_type in CLARIFIER_SLUDGE_OUTPUTS:
            for idx in CLARIFIER_SLUDGE_OUTPUTS[unit_type]:
                if len(unit.outs) > idx and unit.outs[idx]:
                    candidates.append(_resolve_sludge_product(unit.outs[idx]))
        elif unit_type in MBR_SLUDGE_OUTPUTS:
            for idx in MBR_SLUDGE_OUTPUTS[unit_type]:
                if len(unit.outs) > idx and unit.outs[idx]:
                    candidates.append(_resolve_sludge_product(unit.outs[idx]))
        elif 'Clarifier' in unit_type or 'MBR' in unit_type:
            if len(unit.outs) > 1:
                best_sludge = _select_by_biomass(unit.outs[1:])
                if best_sludge:
                    candidates.append(_resolve_sludge_product(best_sludge))
    if not candidates:
        sludge_patterns = ('was', 'sludge', 'waste_sludge')
        exclude_patterns = ('ras', 'return', 'recycle', 'internal', '_ir')
        for s in system.streams:
            if not s:
                continue
            sid_lower = s.ID.lower()
            if any((pat in sid_lower for pat in sludge_patterns)):
                if not any((ex in sid_lower for ex in exclude_patterns)):
                    candidates.append(s)
    if not candidates:
        exclude_patterns = ('ras', 'ir', 'return', 'recycle', 'internal')
        terminal_streams = []
        for s in system.streams:
            if not s:
                continue
            sid_lower = s.ID.lower()
            if any((pat in sid_lower for pat in exclude_patterns)):
                continue
            if hasattr(s, 'sink') and s.sink is None:
                terminal_streams.append(s)
        if terminal_streams:
            best = _select_by_biomass(terminal_streams)
            if best:
                candidates.append(best)
    return _rank_and_dedupe_by_biomass(candidates)

def _resolve_sludge_product(stream, _depth: int=0):
    """Resolve a detected sludge outlet to its terminal product wastage stream.

    A ``CompletelyMixedMBR`` retentate (or clarifier underflow) is frequently
    split downstream into WAS (leaves the system) + RAS (returns to the
    bioreactor). The retentate itself is a non-product intermediate whose
    ``.state`` is proxied through its sink's ``_ins_QC``. BioSTEAM builds the
    dynamic ``SystemScope`` inside ``reset_cache`` *before* the per-unit
    ``_init_dynamic`` loop, so a tracked intermediate has no resolvable
    ``.state`` at scope-creation time and its scope records nothing, crashing
    the post-hoc convergence scan with "need at least one array to
    concatenate". The actual wastage is the splitter's product (non-recycle)
    output, which carries the same solids composition and tracks robustly.
    Returns the stream unchanged when it already leaves the system as a product
    or is not fed into a splitter.
    """
    if stream is None or _depth > 4:
        return stream
    if getattr(stream, 'sink', None) is None:
        return stream
    sink = stream.sink
    if type(sink).__name__ != 'Splitter':
        return stream
    outs = [o for o in getattr(sink, 'outs', []) if o is not None]
    recycle_pat = ('ras', 'return', 'recycle', 'internal', '_ir', 'mlr')
    products = [o for o in outs if getattr(o, 'sink', None) is None]
    wastage = [o for o in products if not any((p in o.ID.lower() for p in recycle_pat))]
    chosen = wastage or products
    if chosen:
        named = [o for o in chosen if any((w in o.ID.lower() for w in ('was', 'sludge', 'waste')))]
        return (named or chosen)[0]
    named = [o for o in outs if any((w in o.ID.lower() for w in ('was', 'sludge', 'waste')))]
    nxt = _select_by_biomass(named or outs)
    return _resolve_sludge_product(nxt, _depth + 1)

def _select_by_biomass(streams) -> 'WasteStream':
    """Select stream with highest ASM biomass mass flow."""

    def biomass_score(s):
        if not s or not hasattr(s, 'imass'):
            return 0
        score = 0
        for comp in ['X_AUT', 'X_H', 'X_PAO', 'X_ac', 'X_h2']:
            try:
                score += s.imass[comp]
            except Exception:
                pass
        return score
    valid = [s for s in streams if s]
    return max(valid, key=biomass_score, default=None)

def _biomass_score(s) -> float:
    """Calculate biomass score for a stream (numeric value for sorting)."""
    if not s or not hasattr(s, 'imass'):
        return 0.0
    score = 0.0
    for comp in ['X_AUT', 'X_H', 'X_PAO', 'X_ac', 'X_h2']:
        try:
            score += float(s.imass[comp])
        except Exception:
            pass
    return score

def _rank_and_dedupe_by_biomass(candidates) -> List['WasteStream']:
    """Rank candidates by biomass and remove duplicates."""
    seen = set()
    unique = []
    for s in candidates:
        if s and id(s) not in seen:
            seen.add(id(s))
            unique.append(s)
    return sorted(unique, key=_biomass_score, reverse=True)

def _detect_effluent_streams(system: 'System') -> List['WasteStream']:
    """
    Auto-detect effluent streams for convergence tracking.

    Uses multiple strategies with priority:
    1. Streams with "effluent" in name
    2. First output of clarifier units (outs[0] is clarified effluent)
    3. Terminal streams with lowest TSS (clear water = effluent)

    Parameters
    ----------
    system : System
        QSDsan System

    Returns
    -------
    List[WasteStream]
        Detected effluent streams
    """
    candidates = []
    role_candidates = get_streams_by_role(system, 'effluent', 'permeate')
    if role_candidates:
        return role_candidates
    for s in system.streams:
        if s and 'effluent' in s.ID.lower():
            candidates.append(s)
    if candidates:
        return candidates
    clarifier_types = ('Clarifier', 'MBR', 'FlatBottom', 'IdealClarifier')
    for unit in system.units:
        unit_type = type(unit).__name__
        if any((ct in unit_type for ct in clarifier_types)):
            if len(unit.outs) > 0 and unit.outs[0]:
                candidates.append(unit.outs[0])
    if candidates:
        return candidates
    exclude_patterns = ('was', 'sludge', 'ras', 'return', 'recycle', 'biogas', 'gas')
    terminal_streams = []
    for s in system.streams:
        if not s:
            continue
        sid_lower = s.ID.lower()
        if any((pat in sid_lower for pat in exclude_patterns)):
            continue
        if hasattr(s, 'sink') and s.sink is None:
            terminal_streams.append(s)
    if terminal_streams:

        def tss_score(s):
            """Lower TSS = more likely to be effluent."""
            if not hasattr(s, 'get_TSS'):
                return float('inf')
            try:
                return s.get_TSS()
            except Exception:
                return float('inf')
        best = min(terminal_streams, key=tss_score, default=None)
        if best:
            return [best]
    for s in system.products:
        if s and 'gas' not in s.ID.lower() and ('biogas' not in s.ID.lower()):
            return [s]
    return []

def _run_resume_segment(system: 'System', *, dynamic_controls: Optional[Dict[str, Any]], disturbance_schedule: Optional[Dict[str, Any]], duration_days: float, timestep_hours: float, method: str, t_eval: Optional[List[float]], start_time_days: float, resume_state_hook: Optional[Any]) -> Optional[Dict[str, Any]]:
    """Resume a B1-restored twin for ``duration_days`` from ``start_time_days``.

    The reconciliation hook runs exactly once on the restored state, before the
    first integrated segment (see ``run_sampled_data_system``'s resume branch).
    With a controller/disturbance schedule the resume goes through the
    sampled-data driver; a bare resume integrates a single absolute-time window
    with ``state_reset_hook=None`` so the restored (and reconciled) state is
    never cleared. The hook is invoked here for the bare path because that path
    does not go through the sampled-data driver.
    """
    import numpy as np
    from qsdsan_engine_mcp.utils.run_to_convergence import run_sampled_data_system
    timestep_days = timestep_hours / 24.0
    if dynamic_controls or disturbance_schedule:
        return run_sampled_data_system(system, dynamic_controls=dynamic_controls, disturbance_schedule=disturbance_schedule, duration_days=duration_days, timestep_days=timestep_days, method=method, state_reset_hook=None, max_step_days=timestep_days, start_time_days=start_time_days, resume=True, resume_state_hook=resume_state_hook)
    if resume_state_hook is not None:
        resume_state_hook(system)
    end_days = start_time_days + duration_days
    resume_eval = np.arange(start_time_days, end_days + timestep_days, timestep_days)
    resume_eval = resume_eval[resume_eval <= end_days + 1e-09].tolist()
    if not resume_eval or abs(resume_eval[-1] - end_days) > 1e-09:
        resume_eval.append(end_days)
    system.simulate(state_reset_hook=None, t_span=(start_time_days, end_days), t_eval=resume_eval, method=method, max_step=timestep_days)
    return None

def _apply_ph_solver_physicality_gate(results: Dict[str, Any], system: Any=None) -> Dict[str, Any]:
    """Attach fail-closed charge-solve and state-projection diagnostics."""
    import numpy as np
    from qsdsan_engine_mcp.models.physicality import ph_solve_failure_breakdown, ph_solve_failures, state_projection_failure_report
    failure_count = ph_solve_failures()
    failure_breakdown = ph_solve_failure_breakdown()
    failures = []
    if failure_count:
        failures.append(f'charge-balance pH solve fell back to neutral pH {failure_count} time(s); affected variants={failure_breakdown}')
    projection_report = state_projection_failure_report()
    projection_failures = int(projection_report['event_count'])
    if projection_failures:
        failures.append(f'material negative/nonfinite native states required numerical projection {projection_failures} time(s); contexts={projection_report['events_by_context']}')
    final_state_minimum = None
    final_state_nonfinite_count = 0
    final_state = getattr(system, '_state', None) if system is not None else None
    if final_state is not None:
        try:
            state_array = np.asarray(final_state, dtype=float)
            finite = np.isfinite(state_array)
            final_state_nonfinite_count = int(state_array.size - np.count_nonzero(finite))
            if np.any(finite):
                final_state_minimum = float(np.min(state_array[finite]))
        except (TypeError, ValueError):
            final_state_nonfinite_count = 1
        if final_state_nonfinite_count or (final_state_minimum is not None and final_state_minimum < -1e-06):
            failures.append(f'final native system state is nonphysical: minimum={final_state_minimum}, nonfinite_count={final_state_nonfinite_count}')
    physicality_ok = not failures
    prior_result_valid = results.get('result_valid') is not False
    results['physicality'] = {'physicality_ok': physicality_ok, 'ph_solve_failure_count': failure_count, 'ph_solve_failure_breakdown': failure_breakdown, 'state_projection': projection_report, 'final_state_minimum': final_state_minimum, 'final_state_nonfinite_count': final_state_nonfinite_count, 'failures': failures}
    results['physicality_ok'] = physicality_ok
    results['physicality_failures'] = failures
    results['result_valid'] = physicality_ok and prior_result_valid
    if not physicality_ok:
        results['simulation_completed'] = False
        results['simulation']['status'] = 'invalid_ph_charge_solve' if failure_count and (not projection_failures) and (len(failures) == 1) else 'invalid_physicality'
        results['recommendation_eligible'] = False
    elif not prior_result_valid:
        results['recommendation_eligible'] = False
    return results

def simulate_compiled_system(system: 'System', duration_days: float=1.0, timestep_hours: float=1.0, method: str='RK23', t_eval: Optional[List[float]]=None, state_reset_hook: str='reset_cache', output_dir: Optional[Path]=None, model_type: str='ASM2d', effluent_stream_ids: Optional[List[str]]=None, biogas_stream_ids: Optional[List[str]]=None, include_components: bool=False, track: Optional[List[str]]=None, export_state_to: Optional[Path]=None, run_to_convergence: bool=False, convergence_atol: float=0.1, convergence_rtol: float=0.001, check_interval_days: float=2.0, max_duration_days: Optional[float]=None, convergence_stream_ids: Optional[Dict[str, List[str]]]=None, convergence_components: Optional[Dict[str, List[str]]]=None, dynamic_controls: Optional[Dict[str, Any]]=None, disturbance_schedule: Optional[Dict[str, Any]]=None, target_srt_days: Optional[float]=None, srt_tolerance: float=0.1, max_srt_iterations: int=10, resume_from_checkpoint: Optional[Dict[str, Any]]=None, reconciliation_measurements: Optional[Dict[str, Any]]=None, reconciliation_options: Optional[Dict[str, Any]]=None, element_history: Optional[Dict[str, Any]]=None) -> Dict[str, Any]:
    """
    Simulate a compiled QSDsan System.

    Args:
        system: Compiled QSDsan System
        duration_days: Simulation duration in days (used when run_to_convergence=False)
        timestep_hours: Output timestep in hours
        method: ODE solver method (RK23, RK45, BDF). Auto-set to BDF when run_to_convergence=True.
        t_eval: Custom evaluation times (days). If None, uses timestep.
        state_reset_hook: Method name for state reset
        output_dir: Directory for output files
        model_type: Process model type for result analysis
        effluent_stream_ids: Streams for effluent quality analysis
        biogas_stream_ids: Streams for biogas analysis (mADM1 only)
        include_components: Include full component breakdown in results
        track: Stream IDs to track dynamically during simulation
        export_state_to: Path to export final effluent state as StreamState JSON
        run_to_convergence: If True, run until steady state (default False)
        convergence_atol: Absolute tolerance for convergence (default 0.1 mg/L/d)
        convergence_rtol: Relative tolerance for convergence (default 1e-3)
        check_interval_days: Days between convergence checks (default 2.0)
        max_duration_days: Maximum simulation time for convergence mode
        convergence_stream_ids: Explicit streams for convergence:
            {"effluent": ["eff1"], "sludge": ["was1"]}
        convergence_components: Explicit components to check:
            {"effluent": ["S_NH4", "S_NO3"], "sludge": ["X_AUT", "X_H"]}
        dynamic_controls: Optional sampled-data Sensor/PID/Actuator loop specs.
            Fast DO/pH controls run in fixed-duration or convergence mode. SRT
            remains handled by the existing supervisory target_srt_days search.
        disturbance_schedule: Optional declarative feed-disturbance schedule
            (load shocks, pH/alkalinity excursions, CIP slugs) applied at
            controller-sample boundaries. Runs open-loop (no controller) or
            closed-loop (with dynamic_controls). Not applied in target_srt_days
            mode (a supervisory steady-state search).
        target_srt_days: Target SRT in days. If set, Q_was is iteratively adjusted
            to achieve the target SRT at steady state. Implies run_to_convergence=True. (Phase 12)
        srt_tolerance: Relative tolerance on achieved SRT (default 0.1 = 10%).
        max_srt_iterations: Maximum Q_was adjustment iterations for SRT control (default 10).

    Returns:
        Dict with simulation results including effluent quality, removal efficiency, etc.
        When run_to_convergence=True, also includes:
        - simulation.converged_at_days: Time when steady state was reached
        - simulation.convergence_status: 'converged' or 'max_time_reached'
        - simulation.convergence_metrics: Detailed convergence diagnostics
        When target_srt_days is set, also includes:
        - srt_control: Dict with achieved_srt_days, q_was_optimal, srt_iterations
    """
    import numpy as np
    from qsdsan_engine_mcp.models.physicality import reset_ph_solve_failures, reset_state_projection_failures
    reset_ph_solve_failures()
    reset_state_projection_failures()
    converged_at = None
    conv_status = None
    conv_metrics = None
    actual_duration = duration_days
    simulation_method = method
    srt_days = None
    control_results = None
    resume_state_hook = None
    checkpoint_restore_summary = None
    reconciliation_summary = None
    resume_start_days = 0.0
    resume_control_manager = None
    resume_disturbance_scheduler = None
    if (reconciliation_measurements or reconciliation_options) and (not resume_from_checkpoint):
        raise ValueError('reconciliation_measurements/reconciliation_options require resume_from_checkpoint; state reconciliation only applies to a restored checkpoint before the first resumed segment')
    if resume_from_checkpoint:
        if not isinstance(resume_from_checkpoint, dict):
            raise ValueError('resume_from_checkpoint must be a checkpoint payload dict')
        if target_srt_days is not None or run_to_convergence:
            raise ValueError('resume_from_checkpoint cannot be combined with target_srt_days or run_to_convergence; resume runs a fixed-duration transient from the restored (and optionally reconciled) state')
        if not getattr(system, 'isdynamic', False):
            raise ValueError('resume_from_checkpoint requires a dynamic system')
        from qsdsan_engine_mcp.utils.state_checkpoint import restore_dynamic_checkpoint
        from qsdsan_engine_mcp.core.control import build_control_manager
        from qsdsan_engine_mcp.core.disturbance import build_disturbance_scheduler
        resume_control_manager = build_control_manager(dynamic_controls)
        resume_disturbance_scheduler = build_disturbance_scheduler(disturbance_schedule)
        checkpoint_restore_summary = restore_dynamic_checkpoint(system, resume_from_checkpoint, control_manager=resume_control_manager, disturbance_scheduler=resume_disturbance_scheduler)
        resume_start_days = float(resume_from_checkpoint.get('time_days', 0.0) or 0.0)
        if reconciliation_measurements:
            from qsdsan_engine_mcp.utils.state_reconciliation import build_observability_map, reconcile_restored_state
            _omap = build_observability_map(system, model_type=model_type, effluent_stream_ids=effluent_stream_ids)

            def resume_state_hook(_sys, _meas=reconciliation_measurements, _opts=reconciliation_options, _map=_omap):
                nonlocal reconciliation_summary
                reconciliation_summary = reconcile_restored_state(_sys, _meas, _map, _opts)
                return reconciliation_summary
    if target_srt_days is not None:
        from qsdsan_engine_mcp.utils.run_to_srt import run_to_target_srt
        from qsdsan_engine_mcp.utils.srt_control import detect_wastage_streams, has_srt_decoupling
        from qsdsan_engine_mcp.utils.convergence import get_convergence_components_for_model
        if not has_srt_decoupling(system):
            logger.warning('No MBR or clarifier detected in system. SRT control is only effective for systems that decouple HRT and SRT.')
        if convergence_stream_ids and 'effluent' in convergence_stream_ids:
            eff_ids = convergence_stream_ids['effluent']
            eff_streams = [s for s in system.streams if s and s.ID in eff_ids]
        elif effluent_stream_ids:
            eff_streams = [s for s in system.streams if s and s.ID in effluent_stream_ids]
        else:
            eff_streams = _detect_effluent_streams(system)
        if convergence_stream_ids and 'sludge' in convergence_stream_ids:
            sludge_ids = convergence_stream_ids['sludge']
            sludge_streams = [s for s in system.streams if s and s.ID in sludge_ids]
        else:
            sludge_streams = _detect_sludge_streams(system)
        explicit_was_streams = detect_wastage_streams(system)
        has_clarifier_actuator = any((type(unit).__name__ == 'FlatBottomCircularClarifier' for unit in getattr(system, 'units', [])))
        if explicit_was_streams:
            was_streams = explicit_was_streams
        elif has_clarifier_actuator and sludge_streams:
            was_streams = sludge_streams
        else:
            raise ValueError("SRT control requires a detectable wastage stream. For MBR systems, add a Splitter output named 'WAS' or 'waste'. For clarifier systems, expose a sludge/wastage outlet.")
        all_convergence_streams = eff_streams + [stream for stream in was_streams if stream not in eff_streams]
        if not all_convergence_streams:
            logger.warning('No streams detected for convergence tracking, using system.products')
            all_convergence_streams = [s for s in system.products if s]
        trackable_streams = [stream for stream in all_convergence_streams if hasattr(stream, 'state')]
        if not trackable_streams:
            raise ValueError('SRT control requires trackable effluent/wastage streams with dynamic state.')
        system.set_dynamic_tracker(*trackable_streams)
        if convergence_components is None:
            default_comps = get_convergence_components_for_model(model_type)
            conv_comps_map = {}
            for s in eff_streams:
                if s:
                    conv_comps_map[s.ID] = default_comps.get('effluent', ['S_NH4', 'S_NO3', 'S_O2'])
            for s in was_streams:
                if s:
                    conv_comps_map[s.ID] = default_comps.get('sludge', ['X_AUT', 'X_H', 'X_PAO'])
        else:
            conv_comps_map = {}
            for s in eff_streams:
                if s:
                    conv_comps_map[s.ID] = convergence_components.get('effluent', ['S_NH4', 'S_NO3'])
            for s in was_streams:
                if s:
                    conv_comps_map[s.ID] = convergence_components.get('sludge', ['X_AUT', 'X_H'])
        if max_duration_days is None:
            max_duration_days = max(100.0, target_srt_days * 4)
        logger.info(f'Running SRT-controlled simulation: target_srt={target_srt_days}d, tolerance={srt_tolerance:.0%}, max_time={max_duration_days:.0f}d')
        if dynamic_controls or disturbance_schedule:
            logger.warning('dynamic_controls / disturbance_schedule were not applied inside target_srt_days mode; SRT remains a supervisory search in this engine path')
            control_results = {'enabled': False, 'reason': 'dynamic_controls and disturbance_schedule are not applied in target_srt_days mode; SRT remains the existing supervisory run_to_srt search. Run a fixed-duration or run_to_convergence transient for disturbance scenarios.'}
        achieved_srt, srt_status, srt_metrics = run_to_target_srt(system=system, target_srt_days=target_srt_days, wastage_streams=was_streams, effluent_streams=None, convergence_streams=all_convergence_streams, convergence_components=conv_comps_map, model_type=model_type, srt_tolerance=srt_tolerance, max_srt_iterations=max_srt_iterations, min_time_multiplier=2.0, check_interval=check_interval_days, atol=convergence_atol, rtol=convergence_rtol, max_time=max_duration_days)
        actual_duration = srt_metrics.get('converged_at_days', srt_metrics.get('converged_at', max_duration_days)) if srt_metrics else max_duration_days
        simulation_method = 'BDF'
        converged_at = actual_duration
        conv_status = srt_status
        conv_metrics = srt_metrics
        srt_days = achieved_srt
        logger.info(f'SRT control complete: achieved_srt={achieved_srt:.1f}d (target={target_srt_days}d), status={srt_status}')
    elif run_to_convergence:
        from qsdsan_engine_mcp.utils.run_to_convergence import run_system_to_steady_state
        from qsdsan_engine_mcp.utils.convergence import get_convergence_components_for_model
        if convergence_stream_ids and 'effluent' in convergence_stream_ids:
            eff_ids = convergence_stream_ids['effluent']
            eff_streams = [s for s in system.streams if s and s.ID in eff_ids]
        elif effluent_stream_ids:
            eff_streams = [s for s in system.streams if s and s.ID in effluent_stream_ids]
        else:
            eff_streams = _detect_effluent_streams(system)
        if convergence_stream_ids and 'sludge' in convergence_stream_ids:
            sludge_ids = convergence_stream_ids['sludge']
            sludge_streams = [s for s in system.streams if s and s.ID in sludge_ids]
        else:
            sludge_streams = _detect_sludge_streams(system)
        all_convergence_streams = eff_streams + sludge_streams
        if not all_convergence_streams:
            logger.warning('No streams detected for convergence tracking, using system.products')
            all_convergence_streams = [s for s in system.products if s]
        system.set_dynamic_tracker(*all_convergence_streams)
        if convergence_components is None:
            default_comps = get_convergence_components_for_model(model_type)
            conv_comps_map = {}
            for s in eff_streams:
                if s:
                    conv_comps_map[s.ID] = default_comps.get('effluent', ['S_NH4', 'S_NO3', 'S_O2'])
            for s in sludge_streams:
                if s:
                    conv_comps_map[s.ID] = default_comps.get('sludge', ['X_AUT', 'X_H', 'X_PAO'])
        else:
            conv_comps_map = {}
            for s in eff_streams:
                if s:
                    conv_comps_map[s.ID] = convergence_components.get('effluent', ['S_NH4', 'S_NO3'])
            for s in sludge_streams:
                if s:
                    conv_comps_map[s.ID] = convergence_components.get('sludge', ['X_AUT', 'X_H'])
        if max_duration_days is None:
            if model_type.upper() in ('MADM1', 'ADM1'):
                max_duration_days = 500.0
            else:
                max_duration_days = 100.0
        logger.info(f'Running to convergence: max_time={max_duration_days:.0f}d, effluent_streams={[s.ID for s in eff_streams]}, sludge_streams={[s.ID for s in sludge_streams]}')
        converged_at, conv_status, conv_metrics = run_system_to_steady_state(system=system, convergence_streams=all_convergence_streams, convergence_components=conv_comps_map, check_interval=check_interval_days, t_step=timestep_hours / 24, atol=convergence_atol, rtol=convergence_rtol, method='BDF', max_time=max_duration_days, dynamic_controls=dynamic_controls, disturbance_schedule=disturbance_schedule)
        control_results = (conv_metrics or {}).get('dynamic_controls') if conv_metrics else None
        actual_duration = converged_at
        simulation_method = 'BDF'
    elif getattr(system, 'isdynamic', False):
        from qsdsan_engine_mcp.utils.dynamic_hydraulics import prefers_explicit_recycle_solver, stabilize_dynamic_hydraulics
        if t_eval is None:
            t_eval = np.arange(0, duration_days + timestep_hours / 24, timestep_hours / 24).tolist()
        t_span = (0, duration_days)
        sim_kwargs = {'t_span': t_span, 't_eval': t_eval, 'method': method, 'state_reset_hook': state_reset_hook, 'max_step': timestep_hours / 24}
        if track:
            track_streams = []
            for stream_id in track:
                for stream in system.streams:
                    if stream and stream.ID == stream_id:
                        track_streams.append(stream)
                        break
            if track_streams:
                system.set_dynamic_tracker(*track_streams)
        if not resume_from_checkpoint:
            stabilize_dynamic_hydraulics(system)
        simulation_method = method
        if str(sim_kwargs['method']).upper() == 'BDF' and prefers_explicit_recycle_solver(system):
            logger.warning('Using RK23 for guarded high-recycle MBR hydraulics; dense-output BDF is nonphysical for this QSDsan recycle topology')
            sim_kwargs['method'] = 'RK23'
            simulation_method = 'RK23'
        try:
            if resume_from_checkpoint:
                control_results = _run_resume_segment(system, dynamic_controls=resume_control_manager, disturbance_schedule=resume_disturbance_scheduler, duration_days=duration_days, timestep_hours=timestep_hours, method=sim_kwargs['method'], t_eval=t_eval, start_time_days=resume_start_days, resume_state_hook=resume_state_hook)
                simulation_method = f'{sim_kwargs['method']}+resume'
            elif dynamic_controls or disturbance_schedule:
                from qsdsan_engine_mcp.utils.run_to_convergence import run_sampled_data_system
                control_results = run_sampled_data_system(system, dynamic_controls=dynamic_controls, disturbance_schedule=disturbance_schedule, duration_days=duration_days, timestep_days=timestep_hours / 24, method=sim_kwargs['method'], state_reset_hook=state_reset_hook, t_eval=t_eval, max_step_days=timestep_hours / 24)
                _tags = []
                if dynamic_controls:
                    _tags.append('controls')
                if disturbance_schedule:
                    _tags.append('disturbances')
                simulation_method = f'{sim_kwargs['method']}+sampled_{'_'.join(_tags)}'
            else:
                system.simulate(**sim_kwargs)
        except Exception as exc:
            if resume_from_checkpoint:
                raise
            error_str = str(exc).lower()
            if str(method).upper() == 'BDF' and ('invalid value' in error_str or 'could not converge' in error_str or 'array must not contain infs or nans' in error_str):
                logger.warning('BDF failed (%s), retrying fixed-duration solve with RK23', exc)
                stabilize_dynamic_hydraulics(system)
                sim_kwargs['method'] = 'RK23'
                if dynamic_controls or disturbance_schedule:
                    from qsdsan_engine_mcp.utils.run_to_convergence import run_sampled_data_system
                    control_results = run_sampled_data_system(system, dynamic_controls=dynamic_controls, disturbance_schedule=disturbance_schedule, duration_days=duration_days, timestep_days=timestep_hours / 24, method='RK23', state_reset_hook=state_reset_hook, t_eval=t_eval, max_step_days=timestep_hours / 24)
                    _tags = []
                    if dynamic_controls:
                        _tags.append('controls')
                    if disturbance_schedule:
                        _tags.append('disturbances')
                    simulation_method = f'RK23+sampled_{'_'.join(_tags)}'
                else:
                    system.simulate(**sim_kwargs)
                    simulation_method = 'RK23'
            else:
                raise
        actual_duration = duration_days
    else:
        system.converge()
        actual_duration = 0.0
        simulation_method = 'converge'
    results = _extract_simulation_results(system, model_type=model_type, effluent_stream_ids=effluent_stream_ids, biogas_stream_ids=biogas_stream_ids, include_components=include_components)
    if output_dir:
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        try:
            from qsdsan_engine_mcp.utils.diagram import save_system_diagram
            diagram_path = save_system_diagram(system, output_dir / 'flowsheet')
            results['diagram_path'] = str(diagram_path)
        except Exception as e:
            logger.warning(f'Failed to generate diagram: {e}')
        if track:
            try:
                time_series = _extract_flowsheet_timeseries(system, track)
                if time_series and time_series.get('success'):
                    ts_path = output_dir / 'timeseries.json'
                    with open(ts_path, 'w') as f:
                        json.dump(time_series, f, indent=2)
                    results['timeseries_path'] = str(ts_path)
                    results['timeseries_available'] = True
            except Exception as e:
                logger.warning(f'Failed to extract time-series: {e}')
        try:
            stream_states = _extract_stream_states(system)
            if stream_states:
                stream_state_path = output_dir / 'stream_states.json'
                with open(stream_state_path, 'w') as f:
                    json.dump(stream_states, f, indent=2)
                results['stream_states_path'] = str(stream_state_path)
                results['stream_states_available'] = True
        except Exception as e:
            logger.warning(f'Failed to extract stream-state artifacts: {e}')
    if export_state_to:
        export_path = Path(export_state_to)
        export_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            _export_stream_state(system, export_path, model_type, effluent_stream_ids)
            results['exported_state_path'] = str(export_path)
        except Exception as e:
            logger.warning(f'Failed to export stream state: {e}')
    import datetime
    try:
        import qsdsan as qs
        qsdsan_version = getattr(qs, '__version__', 'unknown')
    except Exception:
        qsdsan_version = 'unknown'
    try:
        import biosteam as bst
        biosteam_version = getattr(bst, '__version__', 'unknown')
    except Exception:
        biosteam_version = 'unknown'
    results['metadata'] = {'qsdsan_version': qsdsan_version, 'biosteam_version': biosteam_version, 'engine_version': get_version_info()['engine_version'], 'solver': {'method': simulation_method, 'duration_days': actual_duration, 'timestep_hours': timestep_hours, 'rtol': 0.001, 'atol': 1e-06, 'run_to_convergence': run_to_convergence, 'dynamic_controls': bool(dynamic_controls), 'disturbance_schedule': bool(disturbance_schedule)}, 'timestamp': datetime.datetime.now(datetime.UTC).isoformat().replace('+00:00', 'Z'), 'model_type': model_type}
    results['simulation'] = {'duration_days': actual_duration, 'method': simulation_method, 'status': 'completed', 'run_to_convergence': run_to_convergence or target_srt_days is not None, 'dynamic_controls': bool(dynamic_controls), 'disturbance_schedule': bool(disturbance_schedule)}
    if element_history is not None:
        from qsdsan_engine_mcp.core.element_balance import element_balance, stream_inventory
        results['element_balance'] = element_balance(element_history, duration_days=actual_duration)
        results['element_balance']['model_liquid_endpoints'] = {stream.ID: stream_inventory(stream) for stream in system.streams if getattr(stream, 'phase', None) == 'l' and stream.ID}
    _apply_ph_solver_physicality_gate(results, system)
    if run_to_convergence or target_srt_days is not None:
        results['simulation']['converged_at_days'] = converged_at
        results['simulation']['convergence_status'] = conv_status
        results['simulation']['convergence_metrics'] = conv_metrics
        results['metadata']['solver']['convergence_atol'] = convergence_atol
        results['metadata']['solver']['convergence_rtol'] = convergence_rtol
        asm2d_summary = (results.get('per_engine_summaries') or {}).get('asm2d')
        if isinstance(asm2d_summary, dict) and isinstance(asm2d_summary.get('srt'), dict):
            asm2d_summary['srt']['steady_state_status'] = conv_status
            asm2d_summary['srt']['is_steady_state_srt'] = conv_status in {'converged', 'srt_converged'}
            if not asm2d_summary['srt']['is_steady_state_srt']:
                asm2d_summary['srt']['warning'] = f'SRT was calculated on the final transient state because steady-state status was {conv_status!r}.'
    if target_srt_days is not None:
        results['srt_control'] = {'target_srt_days': target_srt_days, 'achieved_srt_days': srt_days, 'srt_tolerance': srt_tolerance, 'status': conv_status, 'q_was_optimal': conv_metrics.get('q_was_optimal') if conv_metrics else None, 'srt_iterations': conv_metrics.get('srt_iterations') if conv_metrics else None, 'split_locked': conv_metrics.get('split_locked') if conv_metrics else None, 'split_lock': conv_metrics.get('split_lock') if conv_metrics else None, 'warnings': conv_metrics.get('warnings', []) if conv_metrics else []}
    if control_results is not None:
        results['dynamic_controls'] = control_results
        if isinstance(control_results, dict) and 'disturbances' in control_results:
            results['disturbances'] = control_results['disturbances']
    if checkpoint_restore_summary is not None:
        results['checkpoint_restore'] = checkpoint_restore_summary
        results['simulation']['resumed_from_checkpoint'] = True
        results['simulation']['resume_start_days'] = resume_start_days
        results['metadata']['solver']['resumed_from_checkpoint'] = True
    if reconciliation_summary is not None:
        results['state_reconciliation'] = reconciliation_summary
    return results

def _get_model_components(model_type: str) -> Tuple['CompiledComponents', 'Thermo']:
    """Get components and thermo for a model type.

    Model type mapping:
        - mADM1: Custom 63-component ModifiedADM1 with H2S/sulfide support
        - ADM1: Standard QSDsan ADM1 (35 components)
        - ASM2d: Standard QSDsan ASM2d (19 components)
        - ASM1: Standard QSDsan ASM1 (13 components)
        - mASM2d: Modified ASM2d with minerals/ions
    """
    import qsdsan as qs
    from qsdsan import process_models as pc
    if model_type == 'mADM1':
        from qsdsan_engine_mcp.models.madm1 import create_madm1_cmps
        cmps = create_madm1_cmps()
    elif model_type in ('ADM1p', 'ADM1_p_extension'):
        from qsdsan_engine_mcp.core.a1_junction_units import get_canonical_adm1p_cmps
        cmps = get_canonical_adm1p_cmps()
        qs.set_thermo(cmps)
    elif model_type == 'ADM1':
        cmps = pc.create_adm1_cmps()
    elif model_type == 'ASM2d':
        cmps = pc.create_asm2d_cmps()
    elif model_type == 'ASM1':
        cmps = pc.create_asm1_cmps()
    elif model_type == 'mASM2d':
        from qsdsan_engine_mcp.models.masm2d import create_masm2d_components
        cmps = create_masm2d_components()
    elif model_type == 'mASM2d2N':
        from qsdsan_engine_mcp.models.masm2d import create_masm2d_2n_components
        cmps = create_masm2d_2n_components()
    elif model_type == 'mASM2d2N_N2O':
        from qsdsan_engine_mcp.models.masm2d_n2o import create_masm2d_2n_n2o_components
        cmps = create_masm2d_2n_n2o_components()
    else:
        raise ValueError(f'Unknown model type: {model_type}')
    thermo = qs.get_thermo()
    return (cmps, thermo)

def _create_waste_stream(stream_id: str, config: 'StreamConfig', cmps: 'CompiledComponents', model_type: str='ASM2d') -> 'WasteStream':
    """Create a WasteStream from StreamConfig.

    Concentrations can be specified in either mg/L (default) or kg/m3,
    controlled by config.concentration_units. Internal conversion to mg/L
    is performed for kg/m3 inputs since QSDsan uses mg/L.

    Validates concentration bounds and warns if values suggest unit confusion
    (e.g., providing kg/m3 values when mg/L is expected or vice versa).
    """
    from qsdsan_engine_mcp.core.contracts import StreamState
    from qsdsan_engine_mcp.core.conversions.qsdsan_stream import to_qsdsan_stream
    conc_units = getattr(config, 'concentration_units', None)
    bound_warnings = validate_concentration_bounds(config.concentrations, model_type, conc_units)
    for warning in bound_warnings:
        logger.warning(f"Stream '{stream_id}': {warning}")
    stream_state = StreamState.from_concentrations(stream_id=stream_id, model_type=model_type, flow_m3_d=config.flow_m3_d, temperature_K=config.temperature_K, concentration_units=conc_units, concentrations=dict(config.concentrations))
    return to_qsdsan_stream(stream_state)

def _resolve_single_input(input_ref: str, stream_registry: Dict[str, 'WasteStream'], unit_registry: Dict[str, 'SanUnit'], allow_missing: bool=False) -> Optional[Any]:
    """Resolve a single input reference to a stream/port or None.

    Args:
        input_ref: Port notation string (not tuple notation)
        stream_registry: Dict of stream_id -> WasteStream
        unit_registry: Dict of unit_id -> SanUnit
        allow_missing: If True, return None for missing refs (for deferred connections).
                      If False, raise ValueError for missing refs.

    Returns:
        WasteStream, output port, or None if allow_missing=True and not found

    Raises:
        ValueError: If allow_missing=False and the reference cannot be resolved
    """
    from qsdsan_engine_mcp.utils.pipe_parser import parse_port_notation
    ref = parse_port_notation(input_ref)
    if ref.port_type == 'stream':
        if ref.unit_id in stream_registry:
            return stream_registry[ref.unit_id]
        else:
            if ref.unit_id in unit_registry:
                src_unit = unit_registry[ref.unit_id]
                if len(src_unit.outs) > 0:
                    logger.debug(f"Input '{input_ref}' resolved as unit output (implicit -0)")
                    return src_unit.outs[0]
            if allow_missing:
                return None
            raise ValueError(f"Cannot resolve input '{input_ref}': stream not found. Available streams: {list(stream_registry.keys())[:5]}{('...' if len(stream_registry) > 5 else '')}")
    elif ref.port_type == 'output':
        if ref.unit_id in unit_registry:
            src_unit = unit_registry[ref.unit_id]
            if ref.index < len(src_unit.outs):
                return src_unit.outs[ref.index]
            if allow_missing:
                return None
            raise ValueError(f"Cannot resolve input '{input_ref}': unit '{ref.unit_id}' has no output port {ref.index}. Unit has {len(src_unit.outs)} outputs (0-{len(src_unit.outs) - 1})")
        if allow_missing:
            return None
        raise ValueError(f"Cannot resolve input '{input_ref}': unit '{ref.unit_id}' not found. Available units: {list(unit_registry.keys())[:5]}{('...' if len(unit_registry) > 5 else '')}")
    elif ref.port_type == 'direct':
        if ref.unit_id in unit_registry:
            src_unit = unit_registry[ref.unit_id]
            if ref.index < len(src_unit.outs):
                return src_unit.outs[ref.index]
            if allow_missing:
                return None
            raise ValueError(f"Cannot resolve input '{input_ref}': unit '{ref.unit_id}' has no output port {ref.index}")
        if allow_missing:
            return None
        raise ValueError(f"Cannot resolve input '{input_ref}': source unit '{ref.unit_id}' not found")
    elif ref.port_type == 'input':
        if allow_missing:
            return None
        raise ValueError(f"Cannot resolve input '{input_ref}': input port notation (e.g., '1-M1') cannot be used as an input source. Use output notation (e.g., 'M1-0') instead.")
    else:
        if allow_missing:
            return None
        raise ValueError(f"Cannot resolve input '{input_ref}': unknown port type '{ref.port_type}'")
_AERATION_FAIL_CLOSED_MODELS = frozenset({'mASM2d2N', 'mASM2d2N_N2O'})
_TEMPERATURE_AT_CONSTRUCTION_MODELS = frozenset({'mASM2d2N', 'mASM2d2N_N2O'})

def _resolve_model_temperature_K(kwargs: Dict[str, Any], *, unit_id: str, model_type: str | None) -> float | None:
    """Operating temperature (K) for a construction-time-speciated process model.

    ``ModifiedASM2d`` and ``ModifiedASM2d_N2O`` derive ``Ka`` -- and therefore free
    ammonia and free nitrous acid -- from ``pKa`` AT CONSTRUCTION, because the rate
    function takes no temperature argument. Building one with no temperature leaves
    ammonium pinned at the 25 C value pKa 9.25 when a 35 C reactor's is 8.94, which
    UNDERSTATES free ammonia by a factor of 2.00 and understates NOB inhibition with
    it. The model's own docstring says so; until now only the twin path passed
    ``T_op_K``, so every flowsheet built through this function got the 25 C basis
    silently.

    ``T_op_K`` is POPPED: it configures the process model, not the reactor, and
    forwarding it would land it in the QSDsan constructor's ``**kwargs`` as a stray
    attribute. ``T`` is only read -- the aeration resolver needs it in place.

    Returns None when no temperature is available, having said plainly what that costs.
    """
    raw = kwargs.pop('T_op_K', None)
    if raw is None:
        raw = kwargs.get('T')
    if raw is None:
        if model_type in _TEMPERATURE_AT_CONSTRUCTION_MODELS:
            logger.warning("Unit '%s': %s built with no operating temperature, so its acid-base constants stay at 25 C. At 35 C that understates free ammonia ~2x (pKa 9.25 vs 8.94) and free nitrous acid with it, which biases AOB/NOB inhibition towards a healthier plant than the real one. Set T_op_K (K) on the unit to fix it.", unit_id, model_type)
        return None
    try:
        temperature = float(raw)
    except (TypeError, ValueError):
        raise ValueError(f"Unit '{unit_id}': T_op_K={raw!r} is not a temperature in kelvin.") from None
    if not 273.15 <= temperature <= 373.15:
        raise ValueError(f"Unit '{unit_id}': T_op_K={temperature} K is outside 273.15-373.15 K. The Emerson/Harned correlations behind the speciation are fitted over 0-50 C; extrapolating them is how a units slip (C for K) becomes a plausible-looking pH.")
    return temperature

def _resolve_aeration_kwarg(kwargs: Dict[str, Any], *, unit_id: str, model_type: str | None) -> Dict[str, Any]:
    """Turn a declarative ``aeration`` spec dict into a real QSDsan Process.

    A float stays a float (the legacy ideal-DO behaviour, still valid for
    biology-only studies) except under a two-step nitrification model, where it
    is refused: those runs exist to answer oxygen questions that a pinned DO
    cannot express.

    Returns any intermittent duty cycles keyed by kwarg name, for the caller to
    stamp onto the unit once it is constructed. They cannot ride in ``kwargs``
    because everything there is forwarded to the QSDsan constructor.
    """
    duties: Dict[str, Any] = {}
    from qsdsan_engine_mcp.core.aeration_spec import AerationSpecError, build_diffused_aeration, is_aeration_spec, normalize_aeration_spec
    for key in ('aeration', 'crossflow_air'):
        value = kwargs.get(key)
        if is_aeration_spec(value):
            volume = float(kwargs.get('V_max', 0.0) or 0.0)
            do_id = kwargs.get('DO_ID', 'S_O2')
            resolved = normalize_aeration_spec(value, V_m3=volume, T_water_K=kwargs.get('T'), DO_ID=do_id)
            kwargs[key] = build_diffused_aeration(value, unit_id=unit_id, V_m3=volume, DO_ID=do_id, T_water_K=kwargs.get('T'))
            if resolved['duty'] is not None:
                duties[key] = resolved['duty']
            logger.info("Unit '%s': built %s from a %s aeration spec (KLa=%.1f /d, DOsat=%.2f mg/L)", unit_id, key, resolved['mode'], float(kwargs[key].KLa), float(kwargs[key].DOsat))
        elif key == 'aeration' and isinstance(value, (int, float)) and value:
            if model_type in _AERATION_FAIL_CLOSED_MODELS:
                raise AerationSpecError(f"Unit '{unit_id}': aeration={value} is a DO setpoint, which pins dissolved oxygen and forces its derivative to zero -- oxygen supply becomes infinite and oxygen limitation cannot be represented. Model '{model_type}' exists to resolve exactly that. Pass an aeration spec dict instead, e.g. {{'mode': 'fixed_airflow', 'Q_air_scfm': 1600, 'alpha': 0.6, 'SOTE': 0.30, 'd_submergence': 5.0}}.")
    return duties
SHARED_PROCESS_MODEL_RULE = 'the reactors of one compile share one stock process model per (model type, construction temperature, component set, stated growth N source, stated nitrifier kinetics) unless a unit states its own; the default is built once, never eagerly per unit (utils.flowsheet_builder._shared_process_model)'
_SHARED_STOCK_MODELS = ('ASM2d', 'mASM2d', 'mASM2d2N', 'mASM2d2N_N2O', 'ASM1')
GROWTH_N_SOURCE_MODELS = ('mASM2d', 'mASM2d2N')
GROWTH_N_SOURCE_PARAM_RULE = "HOUSE-ASM-NOX-AS-N-SOURCE-DEFAULT-20261206: a CSTR, CompletelyMixedMBR or SBR unit on mASM2d or mASM2d2N may state growth_n_source among its params ({'form': 'nh4_then_nox' | 'nh4_only', 'source': str, 'k_nox_n_source_mg_n_l': float}; a bare form string reads as {'form': it}); the builder pops it, never forwarding it to QSDsan, builds the shared model on it and keys the shared-model cache on it. Unstated, or the default form with no half-saturation, is the default; nh4_only or a stated half-saturation is a study variant that names its source; another model, a stated suspended_growth_model, an unknown key or form refuses by name (utils.flowsheet_builder._growth_n_source_option)"

def _growth_n_source_option(kwargs: Dict[str, Any], *, unit_id: str, model_type: Optional[str]) -> Optional[Tuple[str, Optional[str], Optional[float]]]:
    """GROWTH_N_SOURCE_PARAM_RULE: the unit's stated growth N source, popped from ``kwargs``, as (form, source,
    half-saturation); None for the default."""
    from qsdsan_engine_mcp.models.nox_n_source import GROWTH_N_SOURCES, NH4_ONLY, NH4_THEN_NOX, NOxNSourceRefused, check_k_nox
    raw = kwargs.pop('growth_n_source', None)
    if raw is None:
        return None
    if isinstance(raw, str):
        raw = {'form': raw}
    if not isinstance(raw, dict) or set(raw) - {'form', 'source', 'k_nox_n_source_mg_n_l'}:
        raise ValueError(f"Unit '{unit_id}': growth_n_source={raw!r} is not a form or a dict of form, source and k_nox_n_source_mg_n_l ({GROWTH_N_SOURCE_PARAM_RULE})")
    form, source, k = (raw.get('form', NH4_THEN_NOX), raw.get('source'), raw.get('k_nox_n_source_mg_n_l'))
    if model_type not in GROWTH_N_SOURCE_MODELS:
        raise ValueError(f"Unit '{unit_id}': growth_n_source is stated on {model_type!r}; only {GROWTH_N_SOURCE_MODELS} carry it ({GROWTH_N_SOURCE_PARAM_RULE})")
    if 'suspended_growth_model' in kwargs:
        raise ValueError(f"Unit '{unit_id}': growth_n_source is stated beside its own suspended_growth_model; the model given decides its form ({GROWTH_N_SOURCE_PARAM_RULE})")
    if form not in GROWTH_N_SOURCES:
        raise ValueError(f"Unit '{unit_id}': growth_n_source form {form!r} is not one of {GROWTH_N_SOURCES}")
    try:
        check_k_nox(k)
    except NOxNSourceRefused as error:
        raise ValueError(f"Unit '{unit_id}': {error}") from None
    if k is not None and form == NH4_ONLY:
        raise ValueError(f"Unit '{unit_id}': k_nox_n_source_mg_n_l is stated on nh4_only, which has no oxidised-N branch")
    if source is not None and (not isinstance(source, str)):
        raise ValueError(f"Unit '{unit_id}': growth_n_source source {source!r} is not text")
    source = (source or '').strip() or None
    if form == NH4_THEN_NOX and k is None:
        return None
    if source is None:
        raise ValueError(f"Unit '{unit_id}': growth_n_source {form} (a study variant) names its source ({GROWTH_N_SOURCE_PARAM_RULE})")
    return (form, source, None if k is None else float(k))
NITRIFIER_KINETICS_MODELS = ('mASM2d2N', 'mASM2d2N_N2O')
NITRIFIER_KINETICS_PARAM_RULE = "a CSTR, CompletelyMixedMBR or SBR unit on mASM2d2N or mASM2d2N_N2O that states a temperature (T_op_K, else T) and no suspended_growth_model of its own takes its nitrifier growth and decay at that temperature from the house temperature basis, as the nitrification twin does (models.masm2d.NITRIFIER_RATES_RULE); a unit that states no temperature keeps the model's constructor rates. A unit may state nitrifier_kinetics among its params ({'rates': {name: value in 1/d}, 'source': str, 'above_optimum': bool}; an engineering input of CSTR and CompletelyMixedMBR, core.unit_registry); the builder pops it, never forwarding it to QSDsan, and keys the shared-model cache on it. A stated rate (by the model's own name: mu_AOB, mu_NOB, b_AOB, b_NOB on mASM2d2N; q_AOB_AMO, q_AOB_HAO, mu_NOB, b_AOB, b_NOB on mASM2d2N_N2O) is a study variant that names its source and is written as given in place of the basis's; above_optimum (default false) opts in to the basis's above-optimum growth term. A temperature outside the span of the basis's anchors is carried and flagged extrapolated, never refused. Refused by name: another model, a stated suspended_growth_model, an unknown key or rate name, a rate that is not a finite number >= 0, stated rates with no source, above_optimum that is not true or false, or above_optimum with no stated temperature or where the house basis is not installed (utils.flowsheet_builder._nitrifier_kinetics_option, _apply_nitrifier_kinetics)"
NITRIFICATION_EXTENSIONS_MODELS = ('mASM2d', 'mASM2d2N', 'mASM2d2N_N2O')
NITRIFICATION_EXTENSIONS_PARAM_RULE = "models.masm2d.NITRIFICATION_EXTENSIONS_RULE on the generic build: a CSTR, CompletelyMixedMBR or SBR unit on mASM2d, mASM2d2N or mASM2d2N_N2O is built on the nitrification_extensions setting ('house', the default; 'upstream'; or {extension name: bool}) the unit states, else the one its session states (startup_metadata['nitrification_extensions'], written by utils.session_startup.set_session_nitrification_extensions; the create_flowsheet_session, create_unit, update_unit, set_unit_engineering_inputs and build_from_simulation_seeds tools take it; a unit's own is also an engineering input the unit registry lists, core.unit_registry.NITRIFICATION_EXTENSIONS_INPUT_RULE, and one stated both ways with different values is refused by name). The builder pops a unit's own, never forwarding it to QSDsan, checks it against the registry (engineering_utils.heuristics.nitrification.extensions), hands it to the model's constructor and keys the shared-model cache on it. With nitrifier_rates_at_temperature off the build writes no temperature basis (growth and decay stay as constructed; a rate the unit states is still written); with above_optimum_growth off the unit's above_optimum is not applied. On mASM2d the setting governs the oxidised-N growth source alone: switched off ('upstream'), the build is the upstream class itself, with the setting named as the ammonium-only variant's source; its own 26 rates are upstream's at either value. The setting, each extension's state and the nitrifier rates are reported per process model on BuildInfo.process_models and in a simulation result's process_kinetics. Refused by name: a unit's own setting on another model or unit type or beside its own suspended_growth_model (a session's is not applied there, and a session's mapping reaches a unit only for the extensions its model type carries), whatever the registry refuses, above_optimum_growth true where the unit states no above_optimum, nitrifier_rates_at_temperature true where the unit states no temperature or the temperature basis is not installed, and any setting but 'house' where the registry is not installed (utils.flowsheet_builder._nitrification_extensions_option, _apply_nitrifier_kinetics)"

def _nitrification_extensions_option(kwargs: Dict[str, Any], *, unit_id: str, model_type: Optional[str], session: Optional[Tuple[Any, bool]]=None) -> Any:
    """NITRIFICATION_EXTENSIONS_PARAM_RULE: the unit's nitrification_extensions setting (its own, popped from
    ``kwargs``, else the session's) as the registry's hashable key: None for the default ('house'), 'upstream', or
    sorted (extension name, bool) pairs."""
    from qsdsan_engine_mcp.models.masm2d import nitrification_extensions_registry
    own = kwargs.pop(NITRIFICATION_EXTENSIONS_KEY, None)

    def _states(setting: Any) -> Any:
        return 'house' if isinstance(setting, dict) and (not setting) else setting
    if own is not None and session is not None and session[1] and (_states(session[0]) != _states(own)):
        raise ValueError(f"Unit '{unit_id}': nitrification_extensions is stated twice with different values: {own!r} on its engineering inputs and {session[0]!r} in its session's record ({NITRIFICATION_EXTENSIONS_PARAM_RULE})")
    setting, stated_by_unit = (own, True) if own is not None else session or (None, False)
    if setting is None:
        return None
    if model_type not in NITRIFICATION_EXTENSIONS_MODELS:
        if stated_by_unit:
            raise ValueError(f"Unit '{unit_id}': nitrification_extensions is stated on {model_type!r}; only {NITRIFICATION_EXTENSIONS_MODELS} carry it ({NITRIFICATION_EXTENSIONS_PARAM_RULE})")
        return None
    if 'suspended_growth_model' in kwargs:
        if stated_by_unit:
            raise ValueError(f"Unit '{unit_id}': nitrification_extensions is stated beside its own suspended_growth_model; the model given carries its own setting ({NITRIFICATION_EXTENSIONS_PARAM_RULE})")
        return None
    registry = nitrification_extensions_registry()
    if registry is None:
        if isinstance(setting, (str, dict)) and (setting == 'house' or setting == {}):
            return None
        raise ValueError(f"Unit '{unit_id}': nitrification_extensions={setting!r} is stated, and the house registry is not installed ({NITRIFICATION_EXTENSIONS_PARAM_RULE})")
    try:
        if not stated_by_unit and isinstance(setting, dict):
            setting = {name: value for name, value in setting.items() if model_type in registry.extension(name).model_types}
        return registry.setting_key(setting, model_type)
    except registry.NitrificationExtensionsRefused as error:
        raise ValueError(f"Unit '{unit_id}': {error}") from None

def _nitrification_extensions_setting(key: Any) -> Any:
    """The setting a model constructor takes for the option's key (_nitrification_extensions_option)."""
    if key is None:
        return 'house'
    return key if isinstance(key, str) else dict(key)

def _process_model_kinetics(units: Any) -> List[Dict[str, Any]]:
    """NITRIFICATION_EXTENSIONS_PARAM_RULE: per process model of ``units`` that carries a nitrification_extensions
    record, the units on it, its class, the setting with each extension's state, its nitrifier rates record and its
    growth N source."""
    by_model: Dict[int, Dict[str, Any]] = {}
    for unit in units or ():
        model = getattr(unit, 'suspended_growth_model', None)
        if model is None:
            model = getattr(unit, '_model', None)
        held = getattr(model, '__dict__', {}).get(NITRIFICATION_EXTENSIONS_KEY)
        if not isinstance(held, dict):
            continue
        entry = by_model.setdefault(id(model), {'units': [], 'process_model': type(model).__name__, NITRIFICATION_EXTENSIONS_KEY: _jsonable(held), 'nitrifier_rates': _jsonable(model.__dict__.get('nitrifier_rates')), 'growth_n_source': (model.__dict__.get('growth_n_source') or {}).get('form')})
        entry['units'].append(str(getattr(unit, 'ID', type(unit).__name__)))
    return list(by_model.values())

def _two_step_model_class(model_type: str) -> Any:
    if model_type == 'mASM2d2N':
        from qsdsan_engine_mcp.models.masm2d import ModifiedASM2d
        return ModifiedASM2d
    from qsdsan_engine_mcp.models.masm2d_n2o import ModifiedASM2d_N2O
    return ModifiedASM2d_N2O

def _nitrifier_kinetics_option(kwargs: Dict[str, Any], *, unit_id: str, model_type: Optional[str], temperature_K: Optional[float]) -> Optional[Tuple[bool, Tuple[Tuple[str, float], ...], Optional[str]]]:
    """NITRIFIER_KINETICS_PARAM_RULE: the unit's stated nitrifier kinetics, popped from ``kwargs``, as (above_optimum,
    stated rates, source); None for the default (the temperature basis alone, the above-optimum term off)."""
    raw = kwargs.pop('nitrifier_kinetics', None)
    if raw is None:
        return None
    if not isinstance(raw, dict) or set(raw) - {'rates', 'source', 'above_optimum'}:
        raise ValueError(f"Unit '{unit_id}': nitrifier_kinetics={raw!r} is not a dict of rates, source and above_optimum ({NITRIFIER_KINETICS_PARAM_RULE})")
    if model_type not in NITRIFIER_KINETICS_MODELS:
        raise ValueError(f"Unit '{unit_id}': nitrifier_kinetics is stated on {model_type!r}; only {NITRIFIER_KINETICS_MODELS} carry it ({NITRIFIER_KINETICS_PARAM_RULE})")
    if 'suspended_growth_model' in kwargs:
        raise ValueError(f"Unit '{unit_id}': nitrifier_kinetics is stated beside its own suspended_growth_model; the model given carries its own rates ({NITRIFIER_KINETICS_PARAM_RULE})")
    above = raw.get('above_optimum', False)
    if not isinstance(above, bool):
        raise ValueError(f"Unit '{unit_id}': nitrifier_kinetics above_optimum must be true or false, got {above!r}")
    from qsdsan_engine_mcp.models.masm2d import NitrifierRatesRefused, _checked_rates
    try:
        stated = _checked_rates(raw.get('rates'), _two_step_model_class(model_type)._nitrifier_rate_params, f"Unit '{unit_id}': nitrifier_kinetics rates")
    except NitrifierRatesRefused as error:
        raise ValueError(str(error)) from None
    source = raw.get('source')
    if source is not None and (not isinstance(source, str)):
        raise ValueError(f"Unit '{unit_id}': nitrifier_kinetics source {source!r} is not text")
    source = (source or '').strip() or None
    if stated and source is None:
        raise ValueError(f"Unit '{unit_id}': stated nitrifier rates (a study variant) name their source ({NITRIFIER_KINETICS_PARAM_RULE})")
    if above and temperature_K is None:
        raise ValueError(f"Unit '{unit_id}': nitrifier_kinetics above_optimum is stated with no temperature (T_op_K) to evaluate it at ({NITRIFIER_KINETICS_PARAM_RULE})")
    if not stated and (not above):
        return None
    return (above, tuple(sorted(stated.items())), source)

def _house_nitrifier_basis(temperature_c: float, above_optimum: bool) -> Optional[Tuple[Dict[str, float], Dict[str, Any]]]:
    """NITRIFIER_KINETICS_PARAM_RULE: the house temperature basis at ``temperature_c`` as (the rate set
    models.masm2d.set_nitrifier_rates takes, what it was evaluated at and its provenance); None where the house
    nitrification basis is not installed (the published engine package), the build then keeping the constructor's
    rates as it did."""
    try:
        from puran_mcp_support.engineering.heuristics.nitrification.temperature import ANCHOR_20C, nitrifier_rates_at
    except ModuleNotFoundError as error:
        if 'nitrification' not in (error.name or ''):
            raise
        return None
    rates = nitrifier_rates_at(temperature_c, quiet=True, above_optimum=True) if above_optimum else nitrifier_rates_at(temperature_c, quiet=True)
    basis = {'mu_AOB': rates.mu_AOB, 'mu_NOB': rates.mu_NOB, 'b_AOB': rates.b_AOB, 'b_NOB': rates.b_NOB, 'mu_AOB_20C': ANCHOR_20C['mu_AOB']}
    return (basis, {'temperature_c': rates.temperature_C, 'extrapolated': bool(rates.extrapolated), 'above_optimum': bool(above_optimum), 'provenance': rates.provenance})

def _apply_nitrifier_kinetics(model: Any, model_type: str, T_op_K: Optional[float], option: Optional[Tuple[bool, Tuple[Tuple[str, float], ...], Optional[str]]]) -> Optional[Dict[str, Any]]:
    """NITRIFIER_KINETICS_PARAM_RULE: write the two-step model's nitrifier growth and decay for this build (the house
    basis at ``T_op_K``, then the unit's stated rates) and return the record left on the model; None when nothing is
    written (no temperature, or no house basis installed, and no stated rate)."""
    from qsdsan_engine_mcp.models.masm2d import nitrification_extension_off, set_nitrifier_rates
    above, stated, stated_source = option or (False, (), None)
    held = model.__dict__.get(NITRIFICATION_EXTENSIONS_KEY) or {}
    asked = held.get('stated') if isinstance(held.get('stated'), dict) else {}
    rates_off = nitrification_extension_off(model, 'nitrifier_rates_at_temperature')
    if asked.get('above_optimum_growth') is True and (not above):
        raise ValueError(f"{model_type}: nitrification_extensions['above_optimum_growth'] is true, and the unit states no nitrifier_kinetics above_optimum ({NITRIFICATION_EXTENSIONS_PARAM_RULE})")
    if rates_off or nitrification_extension_off(model, 'above_optimum_growth'):
        above = False
    house = None
    if T_op_K is not None and (not rates_off):
        try:
            house = _house_nitrifier_basis(round(float(T_op_K) - 273.15, 9), above)
        except ValueError as error:
            raise ValueError(f'{model_type} at {float(T_op_K):g} K: {error}') from None
        if house is None:
            if above:
                raise ValueError(f'{model_type}: nitrifier_kinetics above_optimum is stated, and the house nitrification temperature basis is not installed ({NITRIFIER_KINETICS_PARAM_RULE})')
            logger.warning("%s at %.2f K: the house nitrification temperature basis is not installed, so nitrifier growth and decay stay at the model's constructor (20 C) values.", model_type, float(T_op_K))
    if asked.get('nitrifier_rates_at_temperature') is True and house is None:
        why = 'the unit states no temperature (T_op_K)' if T_op_K is None else 'the house nitrification temperature basis is not installed'
        raise ValueError(f"{model_type}: nitrification_extensions['nitrifier_rates_at_temperature'] is true, and {why} ({NITRIFICATION_EXTENSIONS_PARAM_RULE})")
    if isinstance(held.get('extensions'), dict):
        held['extensions']['nitrifier_rates_at_temperature'] = house is not None
        held['extensions']['above_optimum_growth'] = bool(house is not None and above)
    if house is None and (not stated):
        return None
    basis, at = house if house is not None else (None, None)
    parts = []
    if rates_off:
        parts.append(f'nitrifier_rates_at_temperature switched off (nitrification_extensions {held.get('stated')!r}): growth and decay as constructed, no temperature basis')
    if at is not None:
        parts.append(f'house nitrification temperature basis at {at['temperature_c']:g} C ({at['provenance']})')
        if at['extrapolated']:
            parts.append("EXTRAPOLATED: outside the temperature span of the basis's anchors")
    if stated:
        parts.append(f'stated by the unit: {', '.join((name for name, _ in stated))} ({stated_source})')
    record = set_nitrifier_rates(model, basis, stated=dict(stated), source='; '.join(parts), at=at)
    if isinstance(held.get('constants'), dict):
        for name in (*record['from_basis'], *record['stated']):
            if name in held['constants']:
                held['constants'][name] = {'value': record['rates_per_d'][name], 'from': "this build's nitrifier rates (nitrifier_rates)"}
    if at is not None and at['extrapolated']:
        logger.warning("%s: nitrifier growth and decay at %.1f C are EXTRAPOLATED, outside the temperature span of the house basis's anchors; treat the result as a band, not a value.", model_type, at['temperature_c'])
    logger.info('%s nitrifier rates (1/d): %s; %s', model_type, record['rates_per_d'], record['source'])
    return record

def _shared_process_model(model_type: str, T_op_K: Any, cmps: Any, cache: Optional[Dict[Tuple[Any, ...], Any]], growth_n_source: Optional[Tuple[str, Optional[str], Optional[float]]]=None, nitrifier_kinetics: Optional[Tuple[bool, Tuple[Tuple[str, float], ...], Optional[str]]]=None, nitrification_extensions: Any=None) -> Any:
    """SHARED_PROCESS_MODEL_RULE: the compile's one stock model for ``model_type`` (built on first use), on the stated
    ``growth_n_source`` (GROWTH_N_SOURCE_PARAM_RULE; None, the default), ``nitrifier_kinetics``
    (NITRIFIER_KINETICS_PARAM_RULE; None, the default) and ``nitrification_extensions``
    (NITRIFICATION_EXTENSIONS_PARAM_RULE; the option's key, None the default), which key the cache."""
    from qsdsan import process_models as pc
    takes_temperature = model_type in ('mASM2d2N', 'mASM2d2N_N2O')
    key = (model_type, T_op_K if takes_temperature else None, id(cmps), growth_n_source, nitrifier_kinetics, nitrification_extensions)
    extensions = _nitrification_extensions_setting(nitrification_extensions)
    if cache is not None and key in cache:
        return cache[key]
    form, source, k_nox = growth_n_source or (None, None, None)
    if model_type == 'ASM2d':
        model = pc.ASM2d()
    elif model_type == 'mASM2d':
        from qsdsan_engine_mcp.models.masm2d import NitrificationExtensionsRefused, nitrification_extensions_plan
        from qsdsan_engine_mcp.models.nox_n_source import NH4_ONLY, NH4_THEN_NOX, NOX_N_SOURCE_RULING_ID, growth_n_source_record, with_nox_n_source
        try:
            switched, record = nitrification_extensions_plan(extensions, model_type, pc.mASM2d, {'growth_n_source': form or NH4_THEN_NOX, 'k_nox_n_source_mg_n_l': k_nox})
        except NitrificationExtensionsRefused as error:
            raise ValueError(str(error)) from None
        if switched.get('growth_n_source') == NH4_ONLY:
            form, k_nox = (NH4_ONLY, None)
            source = f'nitrification_extensions {record['stated']!r}: oxidised_n_growth_source switched off'
        if form == NH4_ONLY:
            model = pc.mASM2d()
            model.__dict__['growth_n_source'] = growth_n_source_record(None, None, {}, source)
        else:
            model = with_nox_n_source(pc.mASM2d(), source=source or NOX_N_SOURCE_RULING_ID, k_nox_n_source_mg_n_l=k_nox)
        model.__dict__[NITRIFICATION_EXTENSIONS_KEY] = record
    elif model_type == 'mASM2d2N':
        from qsdsan_engine_mcp.models.masm2d import ModifiedASM2d, NitrificationExtensionsRefused
        try:
            if growth_n_source is None:
                model = ModifiedASM2d(T_op_K=T_op_K, nitrification_extensions=extensions)
            else:
                model = ModifiedASM2d(T_op_K=T_op_K, growth_n_source=form, k_nox_n_source_mg_n_l=k_nox, nitrification_extensions=extensions)
                if model.growth_n_source.get('form') == form:
                    model.__dict__['growth_n_source'] = {**model.growth_n_source, 'source': source}
        except NitrificationExtensionsRefused as error:
            raise ValueError(str(error)) from None
    elif model_type == 'mASM2d2N_N2O':
        from qsdsan_engine_mcp.models.masm2d import NitrificationExtensionsRefused
        from qsdsan_engine_mcp.models.masm2d_n2o import ModifiedASM2d_N2O
        try:
            model = ModifiedASM2d_N2O(T_op_K=T_op_K, nitrification_extensions=extensions)
        except NitrificationExtensionsRefused as error:
            raise ValueError(str(error)) from None
    elif model_type == 'ASM1':
        model = pc.ASM1()
    else:
        raise ValueError(f'no stock process model for {model_type!r}')
    if model_type in NITRIFIER_KINETICS_MODELS:
        _apply_nitrifier_kinetics(model, model_type, T_op_K, nitrifier_kinetics)
    if cache is not None:
        cache[key] = model
    return model

def _create_san_unit(unit_id: str, config: 'UnitConfig', stream_registry: Dict[str, 'WasteStream'], unit_registry: Dict[str, 'SanUnit'], cmps: 'CompiledComponents', model_type: str='ASM2d', process_model_cache: Optional[Dict[Tuple[Any, ...], Any]]=None, nitrification_extensions: Optional[Tuple[Any, bool]]=None) -> 'SanUnit':
    """Create a SanUnit from UnitConfig with automatic process model instantiation.

    Args:
        unit_id: Unit identifier
        config: UnitConfig with unit_type, params, inputs, outputs
        stream_registry: Registry of created WasteStreams
        unit_registry: Registry of created SanUnits
        cmps: Components for this unit's model type
        model_type: Process model type (ASM2d, ASM1, mASM2d, ADM1, mADM1)

    Returns:
        Configured SanUnit instance
    """
    from qsdsan import unit_operations as sanunits
    from qsdsan_engine_mcp.core.unit_registry import get_unit_spec
    from qsdsan_engine_mcp.utils.pipe_parser import parse_port_notation, is_tuple_notation, parse_tuple_notation
    spec = get_unit_spec(config.unit_type)
    _pending_aeration_duties: Dict[str, Any] = {}
    ins = []
    for input_ref in config.inputs:
        if is_tuple_notation(input_ref):
            port_strs = parse_tuple_notation(input_ref)
            for port_str in port_strs:
                resolved = _resolve_single_input(port_str, stream_registry, unit_registry, allow_missing=True)
                ins.append(resolved)
        else:
            resolved = _resolve_single_input(input_ref, stream_registry, unit_registry, allow_missing=True)
            ins.append(resolved)
    unit_class = _get_unit_class(spec.qsdsan_class)
    kwargs = {'ID': unit_id}
    if getattr(spec, 'is_dynamic', False):
        try:
            if 'isdynamic' in inspect.signature(unit_class.__init__).parameters:
                kwargs.setdefault('isdynamic', True)
        except (TypeError, ValueError):
            pass
    for param, default in spec.optional_params.items():
        if default is not None:
            kwargs[param] = default
    kwargs.setdefault('init_with', 'WasteStream')

    def _register_named_outputs(unit: 'SanUnit') -> 'SanUnit':
        if config.outputs:
            for i, out_name in enumerate(config.outputs):
                if i < len(unit.outs) and out_name and unit.outs[i]:
                    unit.outs[i].ID = out_name
                    stream_registry[out_name] = unit.outs[i]
        return unit
    if ins:
        valid_ins = [s for s in ins if s is not None]
        if config.unit_type == 'Mixer':
            kwargs['ins'] = tuple(valid_ins) if valid_ins else ()
        elif len(valid_ins) == 1:
            kwargs['ins'] = valid_ins[0]
        elif len(valid_ins) > 1:
            kwargs['ins'] = valid_ins
    for param, value in config.params.items():
        if value is not None or param == 'aeration':
            kwargs[param] = value
    if getattr(config, 'aux_config', None):
        kwargs['aux_config'] = config.aux_config
    if getattr(config, 'source_spec', None) is not None:
        kwargs['source_spec'] = config.source_spec
    if config.unit_type == 'HydraulicDelay' and 'tau' in kwargs and ('t_delay' not in kwargs):
        kwargs['t_delay'] = kwargs.pop('tau')
    if config.unit_type in ('CSTR', 'CompletelyMixedMBR'):
        from qsdsan import process_models as pc
        from qsdsan_engine_mcp.utils.dynamic_hydraulics import install_speciated_stripping_guard
        install_speciated_stripping_guard()
        _T_op_K = _resolve_model_temperature_K(kwargs, unit_id=unit_id, model_type=model_type)
        _n_source = _growth_n_source_option(kwargs, unit_id=unit_id, model_type=model_type)
        _nitrifiers = _nitrifier_kinetics_option(kwargs, unit_id=unit_id, model_type=model_type, temperature_K=_T_op_K)
        _extensions = _nitrification_extensions_option(kwargs, unit_id=unit_id, model_type=model_type, session=nitrification_extensions)
        if model_type in _SHARED_STOCK_MODELS:
            if 'suspended_growth_model' not in kwargs:
                kwargs['suspended_growth_model'] = _shared_process_model(model_type, _T_op_K, cmps, process_model_cache, _n_source, _nitrifiers, _extensions)
            if model_type == 'ASM1':
                if kwargs.get('DO_ID') == 'S_O2':
                    kwargs['DO_ID'] = 'S_O'
                    logger.debug(f"Unit '{unit_id}': Changed DO_ID from S_O2 to S_O for ASM1")
                elif 'aeration' in kwargs and kwargs['aeration'] and ('DO_ID' not in kwargs):
                    kwargs['DO_ID'] = 'S_O'
                    logger.debug(f"Unit '{unit_id}': Set DO_ID to S_O for ASM1 aerated reactor")
        else:
            logger.warning(f"Unit '{unit_id}': No suspended_growth_model for model_type '{model_type}'")
        _pending_aeration_duties = _resolve_aeration_kwarg(kwargs, unit_id=unit_id, model_type=model_type)
    elif config.unit_type == 'AnaerobicCSTR':
        from qsdsan import process_models as pc
        if model_type == 'ADM1':
            kwargs.setdefault('model', pc.ADM1())
        else:
            logger.warning(f"Unit '{unit_id}': AnaerobicCSTR typically uses ADM1, got '{model_type}'")
    elif config.unit_type == 'AnaerobicCSTRmADM1':
        if model_type == 'mADM1':
            import qsdsan as qs
            from qsdsan_engine_mcp.models.madm1 import ModifiedADM1
            kwargs.setdefault('thermo', qs.get_thermo())
            kwargs.setdefault('model', ModifiedADM1())
        else:
            logger.warning(f"Unit '{unit_id}': AnaerobicCSTRmADM1 requires mADM1, got '{model_type}'")
    elif config.unit_type == 'AnMBR':
        from qsdsan import process_models as pc
        if model_type == 'ADM1':
            kwargs.setdefault('model', pc.ADM1())
        elif model_type == 'mADM1':
            from qsdsan_engine_mcp.models.madm1 import ModifiedADM1
            kwargs.setdefault('model', ModifiedADM1())
        else:
            logger.warning(f"Unit '{unit_id}': AnMBR typically uses ADM1/mADM1, got '{model_type}'")
    elif config.unit_type == 'ADM1ptomASM2d':
        import qsdsan as qs
        from qsdsan_engine_mcp.core.a1_junction_units import ADM1ptomASM2d_full_custom, get_canonical_adm1p_model, get_canonical_masm2d_cmps, get_canonical_masm2d_model
        qs.set_thermo(get_canonical_masm2d_cmps())
        unit = ADM1ptomASM2d_full_custom(ID=unit_id, upstream=ins[0] if ins else None, thermo=qs.get_thermo(), **{k: v for k, v in config.params.items() if v is not None})
        unit.adm1_model = get_canonical_adm1p_model()
        unit.asm2d_model = get_canonical_masm2d_model()
        return _register_named_outputs(unit)
    elif config.unit_type == 'mASM2dtoADM1p':
        import qsdsan as qs
        from qsdsan_engine_mcp.core.a1_junction_units import get_canonical_adm1p_model, get_canonical_masm2d_model, mASM2dtoMADM1_custom
        from qsdsan_engine_mcp.models.madm1 import create_madm1_cmps
        qs.set_thermo(create_madm1_cmps())
        unit = mASM2dtoMADM1_custom(ID=unit_id, upstream=ins[0] if ins else None, thermo=qs.get_thermo(), **{k: v for k, v in config.params.items() if v is not None})
        unit.asm2d_model = get_canonical_masm2d_model()
        unit.adm1_model = get_canonical_adm1p_model()
        return _register_named_outputs(unit)
    elif config.unit_type == 'SBR':
        from qsdsan import process_models as pc
        _T_op_K = _resolve_model_temperature_K(kwargs, unit_id=unit_id, model_type=model_type)
        _n_source = _growth_n_source_option(kwargs, unit_id=unit_id, model_type=model_type)
        _nitrifiers = _nitrifier_kinetics_option(kwargs, unit_id=unit_id, model_type=model_type, temperature_K=_T_op_K)
        _extensions = _nitrification_extensions_option(kwargs, unit_id=unit_id, model_type=model_type, session=nitrification_extensions)
        if model_type in _SHARED_STOCK_MODELS:
            if 'suspended_growth_model' not in kwargs:
                kwargs['suspended_growth_model'] = _shared_process_model(model_type, _T_op_K, cmps, process_model_cache, _n_source, _nitrifiers, _extensions)
    unit = unit_class(**kwargs)
    if _pending_aeration_duties:
        from qsdsan_engine_mcp.core.aeration_spec import DUTY_ATTR
        for _kwarg_name, _duty in _pending_aeration_duties.items():
            if _kwarg_name == 'aeration':
                setattr(unit, DUTY_ATTR, _duty)
            else:
                setattr(unit, f'{DUTY_ATTR}_{_kwarg_name}', _duty)
        logger.info("Unit '%s': intermittent aeration attached (%s)", unit_id, ', '.join((f'{k}: {d['on_d'] * 1440:.1f} on / {(d['period_d'] - d['on_d']) * 1440:.1f} off min' for k, d in _pending_aeration_duties.items())))
    if config.unit_type == 'Splitter':
        engineering_inputs = getattr(config, 'engineering_inputs', {}) or {}
        aux_config = getattr(config, 'aux_config', {}) or {}
        explicit_lock = engineering_inputs.get('split_locked') if 'split_locked' in engineering_inputs else engineering_inputs.get('lock_split') if 'lock_split' in engineering_inputs else aux_config.get('split_locked') if 'split_locked' in aux_config else (aux_config.get('srt_control') or {}).get('split_locked') if isinstance(aux_config.get('srt_control'), dict) else None
        srt_actuator_seed = engineering_inputs.get('q_was_m3_d') is not None and engineering_inputs.get('target_srt_days') is not None
        split_is_prescribed = bool(explicit_lock) if explicit_lock is not None else engineering_inputs.get('split') is not None and (not srt_actuator_seed)
        unit._srt_control_split_locked = split_is_prescribed
        if split_is_prescribed:
            unit._srt_control_prescribed_split = engineering_inputs.get('split') if engineering_inputs.get('split') is not None else config.params.get('split', getattr(unit, 'split', None))
    return _register_named_outputs(unit)

def _get_unit_class(qsdsan_class: str):
    """Import and return a unit class from its path."""
    from qsdsan import unit_operations as sanunits
    if qsdsan_class.startswith('qsdsan.sanunits.'):
        class_name = qsdsan_class.split('.')[-1]
        if hasattr(sanunits, class_name):
            return getattr(sanunits, class_name)
        raise ValueError(f"Unit class '{class_name}' not found in qsdsan.sanunits")
    parts = qsdsan_class.rsplit('.', 1)
    if len(parts) == 2:
        module_path, class_name = parts
        import importlib
        try:
            module = importlib.import_module(module_path)
            return getattr(module, class_name)
        except (ImportError, AttributeError) as e:
            raise ValueError(f"Failed to import '{qsdsan_class}': {e}")
    raise ValueError(f'Invalid qsdsan_class path: {qsdsan_class}')
EMPTY_INLET_SLOT_RULE = "a deferred connection fills a fan-in inlet slot only where it is empty (None, a MissingStream, or an unsourced, undeclared, zero-flow placeholder); an upstream unit's outlet, run or not, and a declared stream are never empty (utils.flowsheet_builder._is_empty_inlet_slot)"

def _is_empty_inlet_slot(stream: Any, stream_registry: Mapping[str, Any]) -> bool:
    """EMPTY_INLET_SLOT_RULE."""
    if stream is None or type(stream).__name__ == 'MissingStream':
        return True
    if getattr(stream, 'source', None) is not None:
        return False
    stream_id = getattr(stream, 'ID', None)
    if stream_id in stream_registry and stream_registry[stream_id] is stream:
        return False
    return getattr(stream, 'F_mass', 0) == 0

def _wire_connection(conn: 'ConnectionConfig', unit_registry: Dict[str, 'SanUnit'], stream_registry: Dict[str, 'WasteStream'], recycle_streams: List['WasteStream']) -> None:
    """Wire a deferred connection between units.

    Handles all pipe notation formats:
    - Output notation: {"from": "A1-0", "to": "B1"} or {"from": "A1-0", "to": "1-B1"}
    - Direct notation: {"from": "A1-B1", "to": None} (U1-U2 format)
    - Explicit notation: {"from": "A1-0-1-B1", "to": None} (U1-0-1-U2 format)

    Special handling for Mixer units:
    - Mixers have variable inputs via ins=(...) tuple
    - If target input index exceeds current ins length, the connection is appended
    """
    from qsdsan import WasteStream
    from qsdsan_engine_mcp.utils.pipe_parser import parse_port_notation

    def _assign_to_input_port(dst_unit: 'SanUnit', dst_in_idx: int, src_port: 'WasteStream'):
        """Assign source port to destination unit's input, handling Mixer specially."""
        unit_type = type(dst_unit).__name__

        def _refresh_dynamic_input_cache() -> None:
            if getattr(dst_unit, 'isdynamic', False) and hasattr(dst_unit, '_init_dynamic'):
                dst_unit._init_dynamic()

        def _append_deferred_placeholder(index: int) -> None:
            dst_unit.ins.append(WasteStream(ID=f'{dst_unit.ID}_deferred_in{index}', thermo=getattr(dst_unit, 'thermo', None)))
        if dst_in_idx < len(dst_unit.ins):
            dst_unit.ins[dst_in_idx] = src_port
            _refresh_dynamic_input_cache()
            return
        if unit_type in ('Mixer', 'MixTank', 'Tank', 'CSTR'):
            for i, existing_in in enumerate(dst_unit.ins):
                if _is_empty_inlet_slot(existing_in, stream_registry):
                    dst_unit.ins[i] = src_port
                    _refresh_dynamic_input_cache()
                    logger.debug(f'Assigned to empty slot {i} on {dst_unit.ID}')
                    return
            if unit_type in ('Mixer', 'MixTank', 'Tank', 'CSTR'):
                while len(dst_unit.ins) < dst_in_idx:
                    _append_deferred_placeholder(len(dst_unit.ins))
                dst_unit.ins.append(src_port)
                _refresh_dynamic_input_cache()
                logger.debug(f'Appended {src_port.ID} to {dst_unit.ID}.ins')
            else:
                raise ValueError(f"Unit '{dst_unit.ID}' has {len(dst_unit.ins)} inputs, cannot wire to port {dst_in_idx}")
        else:
            raise ValueError(f"Unit '{dst_unit.ID}' ({unit_type}) has no input port {dst_in_idx}. Unit has {len(dst_unit.ins)} inputs (0-{len(dst_unit.ins) - 1})")
    from_ref = parse_port_notation(conn.from_port)
    if from_ref.port_type == 'direct':
        if from_ref.unit_id not in unit_registry:
            raise ValueError(f"Source unit '{from_ref.unit_id}' not found")
        src_unit = unit_registry[from_ref.unit_id]
        src_out_idx = from_ref.index
        if src_out_idx >= len(src_unit.outs):
            raise ValueError(f"Unit '{from_ref.unit_id}' has no output port {src_out_idx}")
        src_port = src_unit.outs[src_out_idx]
        if from_ref.target_unit_id not in unit_registry:
            raise ValueError(f"Target unit '{from_ref.target_unit_id}' not found")
        dst_unit = unit_registry[from_ref.target_unit_id]
        dst_in_idx = from_ref.target_index if from_ref.target_index is not None else 0
        _assign_to_input_port(dst_unit, dst_in_idx, src_port)
        if src_port not in recycle_streams:
            recycle_streams.append(src_port)
        return
    to_ref = parse_port_notation(conn.to_port)
    if from_ref.unit_id not in unit_registry:
        raise ValueError(f"Source unit '{from_ref.unit_id}' not found")
    src_unit = unit_registry[from_ref.unit_id]
    src_out_idx = from_ref.index if from_ref.index >= 0 else 0
    if src_out_idx >= len(src_unit.outs):
        raise ValueError(f"Unit '{from_ref.unit_id}' has no output port {src_out_idx}")
    src_port = src_unit.outs[src_out_idx]
    if to_ref.port_type == 'stream':
        if to_ref.unit_id not in unit_registry:
            raise ValueError(f"Destination unit '{to_ref.unit_id}' not found")
        dst_unit = unit_registry[to_ref.unit_id]
        dst_in_idx = len(dst_unit.ins)
        for i, existing_in in enumerate(dst_unit.ins):
            if existing_in is None or (hasattr(existing_in, 'F_mass') and existing_in.F_mass == 0):
                dst_in_idx = i
                break
    elif to_ref.port_type == 'input':
        if to_ref.unit_id not in unit_registry:
            raise ValueError(f"Destination unit '{to_ref.unit_id}' not found")
        dst_unit = unit_registry[to_ref.unit_id]
        dst_in_idx = to_ref.index
    else:
        raise ValueError(f"Invalid to_port '{conn.to_port}': expected input notation or unit ID")
    _assign_to_input_port(dst_unit, dst_in_idx, src_port)
    if src_port not in recycle_streams:
        recycle_streams.append(src_port)

def _extract_flowsheet_timeseries(system: 'System', track: List[str]) -> Dict[str, Any]:
    """
    Extract time-series data from tracked streams after simulation.

    Args:
        system: Completed QSDsan System
        track: List of stream IDs that were tracked

    Returns:
        Dict with time and component trajectories for each tracked stream
    """
    import numpy as np
    result = {'success': False, 'time': [], 'time_units': 'days', 'streams': {}, 'component_evidence_version': 1, 'omitted_zero_components': {}, 'unavailable_streams': [], 'unavailable_components': {}, 'component_findings': []}
    try:
        tracked_streams = []
        for stream_id in track:
            for stream in system.streams:
                if stream and stream.ID == stream_id:
                    tracked_streams.append(stream)
                    break
        result['unavailable_streams'] = sorted(set(track) - {s.ID for s in tracked_streams})
        if not tracked_streams:
            result['message'] = 'No tracked streams found'
            return result
        first_stream = tracked_streams[0]
        if not hasattr(first_stream, 'scope') or first_stream.scope is None:
            result['message'] = 'No tracking scope available (simulation may not have tracked streams)'
            return result
        scope = first_stream.scope
        if not hasattr(scope, 'time_series') or scope.time_series is None:
            result['message'] = 'No time_series attribute on scope'
            return result
        time_arr = scope.time_series
        if isinstance(time_arr, np.ndarray):
            result['time'] = time_arr.tolist()
        else:
            result['time'] = list(time_arr)
        for stream in tracked_streams:
            stream_data = {}
            zero_components = []
            unavailable_components = set(stream.components.IDs)
            try:
                if hasattr(stream, 'scope') and stream.scope is not None:
                    scope = stream.scope
                    if hasattr(scope, 'record'):
                        record = scope.record
                        if record is not None and len(record) > 0:
                            comp_ids = stream.components.IDs
                            for i, comp_id in enumerate(comp_ids):
                                if i < record.shape[1]:
                                    values = record[:, i]
                                    negative = values < 0
                                    if np.any(values > 0) or np.any(negative):
                                        if isinstance(values, np.ndarray):
                                            stream_data[comp_id] = values.tolist()
                                        else:
                                            stream_data[comp_id] = list(values)
                                        unavailable_components.discard(comp_id)
                                        if np.any(negative):
                                            result['component_findings'].append({'code': 'NEGATIVE_COMPONENT_VALUES', 'stream_id': stream.ID, 'component_id': comp_id, 'negative_count': int(np.count_nonzero(negative)), 'minimum_negative_value': float(np.min(values[negative])), 'standing': 'requires_numerical_or_model_review'})
                                    elif np.all(values == 0):
                                        zero_components.append(comp_id)
                                        unavailable_components.discard(comp_id)
            except Exception as e:
                logger.warning(f'Error extracting time-series for {stream.ID}: {e}')
            if stream_data:
                result['streams'][stream.ID] = stream_data
            if zero_components:
                result['omitted_zero_components'][stream.ID] = sorted(zero_components)
            if unavailable_components:
                result['unavailable_components'][stream.ID] = sorted(unavailable_components)
        result['success'] = bool(result['streams'] or result['omitted_zero_components'])
        result['message'] = f'Extracted {len(result['streams'])} streams with {len(result['time'])} time points'
    except Exception as e:
        result['message'] = f'Error extracting time-series: {str(e)}'
        logger.error(f'Time-series extraction failed: {e}', exc_info=True)
    return result

def _extract_unit_analysis(system: 'System', model_type: str='ASM2d') -> Dict[str, Any]:
    """
    Extract per-unit performance data for every SanUnit in the system.

    This provides detailed analysis for each unit including:
    - Inlet/outlet stream characteristics
    - Unit-specific parameters (volume, HRT, etc.)
    - Removal/conversion efficiencies across the unit
    - Unit type and configuration

    Args:
        system: Completed QSDsan System
        model_type: Process model type for component interpretation

    Returns:
        Dict mapping unit_id -> unit analysis data
    """
    from qsdsan_engine_mcp.utils.stream_analysis import analyze_aerobic_stream, analyze_liquid_stream, calculate_removal_efficiency
    units_data = {}

    def unit_is_anaerobic(unit_obj) -> bool:
        unit_name = type(unit_obj).__name__
        if is_anaerobic:
            return True
        return any((token in unit_name for token in ('Anaerobic', 'ADM1', 'AnMBR', 'InternalCirculationRx', 'AnaerobicBaffledReactor')))
    mt = getattr(model_type, 'value', model_type) if model_type else 'ASM2d'
    mt = str(mt).upper()
    is_anaerobic = mt in ('MADM1', 'ADM1')
    for unit in system.units:
        try:
            unit_id = unit.ID
            unit_type = type(unit).__name__
            unit_anaerobic = unit_is_anaerobic(unit)
            unit_data = {'unit_id': unit_id, 'unit_type': unit_type, 'inlet_ids': [s.ID for s in unit.ins if s], 'outlet_ids': [s.ID for s in unit.outs if s]}
            params = {}
            if hasattr(unit, 'V_max'):
                params['V_max_m3'] = float(unit.V_max) if unit.V_max else None
            if hasattr(unit, 'V_liq'):
                params['V_liq_m3'] = float(unit.V_liq) if unit.V_liq else None
            if hasattr(unit, 'V_gas'):
                params['V_gas_m3'] = float(unit.V_gas) if unit.V_gas else None
            if hasattr(unit, 'HRT'):
                params['HRT_days'] = float(unit.HRT) * 24 if unit.HRT else None
            elif hasattr(unit, 'tau'):
                params['HRT_days'] = float(unit.tau) * 24 if unit.tau else None
            if hasattr(unit, 'T'):
                params['temperature_K'] = float(unit.T) if unit.T else None
            if hasattr(unit, 'aeration'):
                params['aeration_kLa'] = float(unit.aeration) if unit.aeration else None
            if hasattr(unit, 'DO_ID'):
                params['DO_component'] = unit.DO_ID
            if hasattr(unit, 'split'):
                split_val = unit.split
                if split_val is not None:
                    import numpy as np
                    if isinstance(split_val, np.ndarray):
                        params['split_ratio'] = float(split_val[0]) if len(split_val) > 0 else None
                        params['split_is_array'] = True
                    elif hasattr(split_val, '__len__') and (not isinstance(split_val, str)):
                        params['split_ratio'] = float(split_val[0]) if len(split_val) > 0 else None
                        params['split_is_array'] = True
                    else:
                        params['split_ratio'] = float(split_val)
                else:
                    params['split_ratio'] = None
            unit_data['parameters'] = params
            inlet_analysis = []
            for inlet in unit.ins:
                if inlet:
                    try:
                        if unit_anaerobic:
                            analysis = analyze_liquid_stream(inlet)
                        else:
                            analysis = analyze_aerobic_stream(inlet)
                        inlet_analysis.append({'stream_id': inlet.ID, 'flow_m3_d': float(inlet.F_vol * 24) if hasattr(inlet, 'F_vol') else None, 'COD_mg_L': float(inlet.COD) if hasattr(inlet, 'COD') and inlet.COD else None, 'TSS_mg_L': float(inlet.get_TSS()) if hasattr(inlet, 'get_TSS') else None, 'temperature_K': float(inlet.T) if hasattr(inlet, 'T') else None, **{k: v for k, v in analysis.items() if k not in ['success', 'stream_id']}})
                    except Exception as e:
                        inlet_analysis.append({'stream_id': inlet.ID, 'error': str(e)})
            unit_data['inlets'] = inlet_analysis
            outlet_analysis = []
            for outlet in unit.outs:
                if outlet:
                    try:
                        is_gas = any((x in outlet.ID.lower() for x in ['biogas', 'gas', 'off_gas']))
                        if is_gas and unit_anaerobic:
                            from qsdsan_engine_mcp.utils.stream_analysis import analyze_gas_stream
                            analysis = analyze_gas_stream(outlet)
                            outlet_analysis.append({'stream_id': outlet.ID, 'stream_type': 'gas', 'flow_m3_d': float(outlet.F_vol * 24) if hasattr(outlet, 'F_vol') else None, **{k: v for k, v in analysis.items() if k not in ['success', 'stream_id']}})
                        else:
                            if unit_anaerobic:
                                analysis = analyze_liquid_stream(outlet)
                            else:
                                analysis = analyze_aerobic_stream(outlet)
                            outlet_analysis.append({'stream_id': outlet.ID, 'stream_type': 'liquid', 'flow_m3_d': float(outlet.F_vol * 24) if hasattr(outlet, 'F_vol') else None, 'COD_mg_L': float(outlet.COD) if hasattr(outlet, 'COD') and outlet.COD else None, 'TSS_mg_L': float(outlet.get_TSS()) if hasattr(outlet, 'get_TSS') else None, 'temperature_K': float(outlet.T) if hasattr(outlet, 'T') else None, **{k: v for k, v in analysis.items() if k not in ['success', 'stream_id']}})
                    except Exception as e:
                        outlet_analysis.append({'stream_id': outlet.ID, 'error': str(e)})
            unit_data['outlets'] = outlet_analysis
            if inlet_analysis and outlet_analysis:
                first_inlet = inlet_analysis[0] if inlet_analysis else None
                first_outlet = next((o for o in outlet_analysis if o.get('stream_type') != 'gas'), outlet_analysis[0] if outlet_analysis else None)
                if first_inlet and first_outlet:
                    removal = {}
                    inlet_cod = first_inlet.get('COD_mg_L')
                    outlet_cod = first_outlet.get('COD_mg_L')
                    if inlet_cod and outlet_cod and (inlet_cod > 0):
                        removal['COD_removal_pct'] = calculate_removal_efficiency(inlet_cod, outlet_cod)
                    inlet_tss = first_inlet.get('TSS_mg_L')
                    outlet_tss = first_outlet.get('TSS_mg_L')
                    if inlet_tss and outlet_tss and (inlet_tss > 0):
                        removal['TSS_removal_pct'] = calculate_removal_efficiency(inlet_tss, outlet_tss)
                    inlet_tn = first_inlet.get('TN_mg_L') or first_inlet.get('TKN_mg_L')
                    outlet_tn = first_outlet.get('TN_mg_L') or first_outlet.get('TKN_mg_L')
                    if inlet_tn and outlet_tn and (inlet_tn > 0):
                        removal['TN_removal_pct'] = calculate_removal_efficiency(inlet_tn, outlet_tn)
                    if removal:
                        unit_data['removal_efficiency'] = removal
            units_data[unit_id] = unit_data
        except Exception as e:
            logger.warning(f'Failed to analyze unit {unit.ID}: {e}')
            units_data[unit.ID] = {'unit_id': unit.ID, 'error': str(e)}
    return units_data

def _to_float(value: Any) -> Optional[float]:
    try:
        if value is None:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None

def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if hasattr(value, 'tolist'):
        return _jsonable(value.tolist())
    return str(value)

def _stream_component_concentrations(stream: Any) -> Dict[str, float]:
    concentrations: Dict[str, float] = {}
    components = getattr(stream, 'components', None)
    iconc = getattr(stream, 'iconc', None)
    for comp_id in getattr(components, 'IDs', ()) or ():
        try:
            value = float(iconc[comp_id])
        except Exception:
            continue
        if value > 0:
            concentrations[str(comp_id)] = value
    return concentrations

def _stream_summary(stream: Any) -> Dict[str, Any]:
    summary: Dict[str, Any] = {'stream_id': str(getattr(stream, 'ID', '')), 'phase': getattr(stream, 'phase', None)}
    flow = _to_float(getattr(stream, 'F_vol', None))
    if flow is not None:
        summary['flow_m3_d'] = flow * 24.0
    temperature = _to_float(getattr(stream, 'T', None))
    if temperature is not None:
        summary['temperature_K'] = temperature
    for attr, key in {'COD': 'COD_mg_L', 'TN': 'TN_mg_L', 'TP': 'TP_mg_L', 'TDS': 'TDS_mg_L'}.items():
        value = _to_float(getattr(stream, attr, None))
        if value is not None:
            summary[key] = value
    get_tss = getattr(stream, 'get_TSS', None)
    if callable(get_tss):
        tss = _to_float(get_tss())
        if tss is not None:
            summary['TSS_mg_L'] = tss
    components = _stream_component_concentrations(stream)
    if components:
        summary['components'] = components
    return summary

def _extract_predicted_streams_from_system(system: 'System') -> Dict[str, Dict[str, Any]]:
    predicted: Dict[str, Dict[str, Any]] = {}
    for stream in getattr(system, 'outs', ()) or ():
        if not stream:
            continue
        stream_id = str(getattr(stream, 'ID', ''))
        if stream_id:
            predicted[stream_id] = _stream_summary(stream)
    return predicted

def _component_ids_for_unit(unit: Any) -> List[str]:
    candidates: list[Any] = []
    candidates.extend(getattr(unit, 'outs', ()) or ())
    candidates.extend(getattr(unit, 'ins', ()) or ())
    for stream in candidates:
        components = getattr(stream, 'components', None)
        ids = [str(c) for c in getattr(components, 'IDs', ()) or ()]
        if ids:
            return ids
    components = getattr(unit, 'components', None)
    return [str(c) for c in getattr(components, 'IDs', ()) or ()]

def _flatten_state_vector(state: Any) -> List[Any]:
    values = _jsonable(state)
    if isinstance(values, list) and values and isinstance(values[-1], list):
        values = values[-1]
    if isinstance(values, list):
        return values
    return []

def _state_component_map(unit: Any) -> Dict[str, float]:
    component_ids = _component_ids_for_unit(unit)
    values = _flatten_state_vector(getattr(unit, 'state', None))
    if not component_ids or not values:
        return {}
    out: Dict[str, float] = {}
    for comp_id, value in zip(component_ids, values):
        numeric = _to_float(value)
        if numeric is not None:
            out[comp_id] = numeric
    return out

def _looks_biological_unit(unit: Any) -> bool:
    label = f'{getattr(unit, 'ID', '')} {type(unit).__name__}'.lower()
    return any((token in label for token in ('aerobic', 'anaerobic', 'anoxic', 'oxic', 'activated', 'asm', 'adm', 'cstr', 'reactor', 'mbr')))

def _extract_unit_mlss(unit: Any, state_map: Dict[str, float]) -> Optional[float]:
    for stream in getattr(unit, 'outs', ()) or ():
        get_tss = getattr(stream, 'get_TSS', None)
        if callable(get_tss):
            value = _to_float(get_tss())
            if value is not None:
                return value
    solids = [value for key, value in state_map.items() if key.startswith('X_') or key in {'X_H', 'X_AUT', 'X_I', 'X_BH', 'X_BA'}]
    if solids:
        return float(sum(solids))
    return None

def _extract_asm_bio_from_system(system: 'System') -> Dict[str, Any]:
    biological_units: Dict[str, Dict[str, Any]] = {}
    top_level_values: Dict[str, list[float]] = {'X_H': [], 'X_AUT': [], 'X_I': []}
    for unit in getattr(system, 'units', ()) or ():
        if not _looks_biological_unit(unit):
            continue
        state_map = _state_component_map(unit)
        unit_payload: Dict[str, Any] = {key: state_map[key] for key in ('X_H', 'X_AUT', 'X_I') if key in state_map}
        for key in top_level_values:
            if key in state_map:
                top_level_values[key].append(state_map[key])
        mlss = _extract_unit_mlss(unit, state_map)
        if mlss is not None:
            unit_payload['MLSS'] = mlss
        srt = _to_float(getattr(unit, 'SRT', None))
        if srt is not None:
            unit_payload['SRT'] = srt
        if unit_payload:
            biological_units[str(getattr(unit, 'ID', type(unit).__name__))] = unit_payload
    asm_bio: Dict[str, Any] = {}
    for key, values in top_level_values.items():
        if values:
            asm_bio[key] = sum(values) / len(values)
    if biological_units:
        asm_bio['biological_unit_states'] = biological_units
    return asm_bio

def _capture_system_svg(system: 'System') -> str:
    diagram = getattr(system, 'diagram', None)
    if not callable(diagram):
        raise RuntimeError('QSDsan system has no diagram() method')
    graph = diagram(kind='thorough', format='svg', display=False, number=True, label=True)
    if isinstance(graph, bytes):
        return graph.decode('utf-8').strip()
    if isinstance(graph, str):
        return graph.strip()
    pipe = getattr(graph, 'pipe', None)
    if callable(pipe):
        svg = pipe(format='svg')
        if isinstance(svg, bytes):
            return svg.decode('utf-8').strip()
        if isinstance(svg, str):
            return svg.strip()
    repr_svg = getattr(graph, '_repr_svg_', None)
    if callable(repr_svg):
        svg = repr_svg()
        if isinstance(svg, str):
            return svg.strip()
    raise RuntimeError("QSDsan system.diagram(format='svg') did not return SVG content")

def _capture_sfiles_string(system: 'System') -> str:
    get_sfiles = getattr(system, 'get_SFILES', None)
    if callable(get_sfiles):
        rendered = get_sfiles()
        if rendered is not None:
            return str(rendered).strip()
    units = [str(getattr(unit, 'ID', type(unit).__name__)) for unit in getattr(system, 'units', ()) or ()]
    streams = [str(getattr(stream, 'ID', '')) for stream in getattr(system, 'streams', ()) or () if stream]
    return '\n'.join([f'System: {getattr(system, 'ID', '')}', f'Units: {', '.join(units)}', f'Streams: {', '.join(streams)}']).strip()

def _capture_state_summary(system: 'System') -> Dict[str, Any]:
    get_state_summary = getattr(system, 'get_state_summary', None)
    if callable(get_state_summary):
        summary = get_state_summary()
        if isinstance(summary, dict):
            return _jsonable(summary)
        return {'summary': _jsonable(summary)}
    return {str(getattr(unit, 'ID', type(unit).__name__)): state_map for unit in getattr(system, 'units', ()) or () if (state_map := _state_component_map(unit))}

def _capture_in_memory_diagnostics(system: 'System') -> Dict[str, Any]:
    captured: Dict[str, Any] = {}
    errors: list[str] = []
    try:
        svg = _capture_system_svg(system)
        if svg:
            captured['flowsheet_svg'] = svg
    except Exception as exc:
        errors.append(f'flowsheet_svg: {exc}')
    try:
        sfiles = _capture_sfiles_string(system)
        if sfiles:
            captured['sfiles_string'] = sfiles
    except Exception as exc:
        errors.append(f'sfiles_string: {exc}')
    try:
        state_summary = _capture_state_summary(system)
        if state_summary:
            captured['state_summary'] = state_summary
    except Exception as exc:
        errors.append(f'state_summary: {exc}')
    try:
        asm_bio = _extract_asm_bio_from_system(system)
        if asm_bio:
            captured['asm_bio'] = asm_bio
    except Exception as exc:
        errors.append(f'asm_bio: {exc}')
    try:
        predicted_streams = _extract_predicted_streams_from_system(system)
        if predicted_streams:
            captured['predicted_streams'] = predicted_streams
    except Exception as exc:
        errors.append(f'predicted_streams: {exc}')
    process_kinetics = _process_model_kinetics(getattr(system, 'units', ()) or ())
    if process_kinetics:
        captured['process_kinetics'] = process_kinetics
    if errors:
        captured['diagnostic_capture_errors'] = errors
    return captured

def _extract_simulation_results(system: 'System', model_type: str='ASM2d', effluent_stream_ids: Optional[List[str]]=None, biogas_stream_ids: Optional[List[str]]=None, include_components: bool=False) -> Dict[str, Any]:
    """Extract simulation results from a completed system.

    Args:
        system: Completed QSDsan System
        model_type: Process model type for component interpretation
        effluent_stream_ids: Streams for effluent analysis
        biogas_stream_ids: Streams for biogas analysis
        include_components: Include full component breakdown for each stream
    """
    from qsdsan_engine_mcp.utils.stream_analysis import analyze_aerobic_stream, analyze_liquid_stream, analyze_gas_stream, calculate_removal_efficiency
    results = {'system_id': system.ID, 'simulation_completed': True, 'units': [u.ID for u in system.units], 'streams': [s.ID for s in system.streams if s]}
    results.update(_capture_in_memory_diagnostics(system))

    def unit_is_anaerobic(unit_obj) -> bool:
        unit_name = type(unit_obj).__name__
        return any((token in unit_name for token in ('Anaerobic', 'ADM1', 'AnMBR', 'InternalCirculationRx', 'AnaerobicBaffledReactor')))

    def stream_from_anaerobic_unit(stream_obj) -> bool:
        for unit in system.units:
            if any((outlet is stream_obj for outlet in getattr(unit, 'outs', ()))):
                return unit_is_anaerobic(unit)
        return False

    def stream_looks_like_biogas(stream_obj) -> bool:
        if not stream_obj:
            return False
        stream_id = getattr(stream_obj, 'ID', '').lower()
        phase = getattr(stream_obj, 'phase', None)
        if phase == 'g':
            return True
        if any((token in stream_id for token in ('biogas', 'off_gas'))):
            return True
        if 'gas' in stream_id and phase != 'l':
            return True
        if phase == 'l':
            return False
        components = getattr(stream_obj, 'components', None)
        component_ids = set(getattr(components, 'IDs', ()) or ())
        gas_component_ids = {'S_ch4', 'S_CH4', 'S_co2', 'S_CO2', 'S_h2', 'S_H2', 'S_h2s', 'S_H2S', 'S_IS', 'S_IC'}
        return bool(component_ids & gas_component_ids)
    try:
        results['unit_analysis'] = _extract_unit_analysis(system, model_type)
    except Exception as e:
        logger.warning(f'Failed to extract per-unit analysis: {e}')
        results['unit_analysis'] = {'error': str(e)}
    if include_components:
        components_data = {}
        for stream in system.streams:
            if stream:
                try:
                    stream_components = {}
                    for comp_id in stream.components.IDs:
                        try:
                            conc = stream.iconc[comp_id]
                            if conc > 0:
                                stream_components[comp_id] = float(conc)
                        except Exception:
                            pass
                    if stream_components:
                        components_data[stream.ID] = stream_components
                except Exception as e:
                    logger.warning(f'Failed to get components for stream {stream.ID}: {e}')
        if components_data:
            results['components'] = components_data
    if effluent_stream_ids:
        effluent_streams = [s for s in system.streams if s and s.ID in effluent_stream_ids]
    else:
        effluent_streams = [s for s in system.streams if s and 'effluent' in s.ID.lower()]
        if not effluent_streams:
            clarifier_types = ('Clarifier', 'FlatBottomCircularClarifier', 'IdealClarifier', 'PrimaryClarifier')
            for unit in system.units:
                if any((ct in type(unit).__name__ for ct in clarifier_types)):
                    if unit.outs and unit.outs[0] and hasattr(unit.outs[0], 'F_vol') and (unit.outs[0].F_vol > 0):
                        effluent_streams = [unit.outs[0]]
                        break
        if not effluent_streams and system.streams:
            exclude_patterns = ('ras', 'ir', 'was', 'recycle', 'return', 'internal')
            terminal_streams = []
            for s in system.streams:
                if not s:
                    continue
                sid_lower = s.ID.lower()
                if any((pat in sid_lower for pat in exclude_patterns)):
                    continue
                if hasattr(s, 'sink') and s.sink is not None:
                    continue
                if getattr(s, 'phase', 'l') != 'l':
                    continue
                if hasattr(s, 'F_vol') and s.F_vol > 0:
                    terminal_streams.append(s)
            if terminal_streams:

                def effluent_score(s):
                    tss = s.get_TSS() if hasattr(s, 'get_TSS') else 1000
                    flow = s.F_vol if hasattr(s, 'F_vol') else 0
                    if flow < 100 / 24:
                        return float('inf')
                    return tss
                effluent_streams = [min(terminal_streams, key=effluent_score)]
            elif system.streams:
                effluent_streams = [system.streams[-1]]
    if effluent_streams:
        eff = effluent_streams[0]
        try:
            mt = getattr(model_type, 'value', model_type) if model_type else 'ASM2d'
            mt = str(mt).upper()
            if mt in ('MADM1', 'ADM1') or stream_from_anaerobic_unit(eff):
                results['effluent_quality'] = analyze_liquid_stream(eff)
            elif mt == 'ASM1':
                from qsdsan_engine_mcp.utils.analysis.common import analyze_stream_basics
                results['effluent_quality'] = analyze_stream_basics(eff)
            else:
                results['effluent_quality'] = analyze_aerobic_stream(eff)
        except Exception as e:
            logger.warning(f'Failed to calculate effluent quality: {e}')
            results['effluent_quality'] = {'error': str(e)}
    influent_streams = [s for s in system.streams if s and 'influent' in s.ID.lower()]
    if influent_streams and effluent_streams:
        try:
            inf = influent_streams[0]
            eff = effluent_streams[0]
            cod_in = inf.COD if hasattr(inf, 'COD') else 0
            cod_out = eff.COD if hasattr(eff, 'COD') else 0
            tss_in = inf.get_TSS() if hasattr(inf, 'get_TSS') else 0
            tss_out = eff.get_TSS() if hasattr(eff, 'get_TSS') else 0
            results['removal_efficiency'] = {'COD_removal_pct': calculate_removal_efficiency(cod_in, cod_out), 'TSS_removal_pct': calculate_removal_efficiency(tss_in, tss_out)}
            if hasattr(inf, 'TN') and hasattr(eff, 'TN'):
                tn_in = inf.TN if inf.TN else 0
                tn_out = eff.TN if eff.TN else 0
                results['removal_efficiency']['TN_removal_pct'] = calculate_removal_efficiency(tn_in, tn_out)
            if hasattr(inf, 'TP') and hasattr(eff, 'TP'):
                tp_in = inf.TP if inf.TP else 0
                tp_out = eff.TP if eff.TP else 0
                results['removal_efficiency']['TP_removal_pct'] = calculate_removal_efficiency(tp_in, tp_out)
        except Exception as e:
            logger.warning(f'Failed to calculate removal efficiency: {e}')
    try:
        from qsdsan_engine_mcp.models.reactors import sync_madm1_biogas_outlets
        sync_madm1_biogas_outlets(system)
    except Exception as exc:
        logger.debug('biogas outlet sync skipped before result extraction: %s', exc)
    biogas_streams = []
    mt_biogas = getattr(model_type, 'value', model_type) if model_type else 'ASM2d'
    mt_biogas = str(mt_biogas).upper()
    has_anaerobic_units = any((unit_is_anaerobic(unit) for unit in system.units))
    if biogas_stream_ids:
        biogas_streams = [s for s in system.streams if s and s.ID in biogas_stream_ids]
    elif mt_biogas in ('MADM1', 'ADM1') or has_anaerobic_units:
        for unit in system.units:
            if not unit_is_anaerobic(unit):
                continue
            for candidate in getattr(unit, 'outs', ()):
                if candidate and stream_looks_like_biogas(candidate):
                    biogas_streams.append(candidate)
                    break
        if not biogas_streams:
            biogas_streams = [s for s in system.streams if s and stream_looks_like_biogas(s)]
    if biogas_streams:
        try:
            results['biogas'] = analyze_gas_stream(biogas_streams[0])
        except Exception as e:
            logger.warning(f'Failed to calculate biogas composition: {e}')
    try:
        from qsdsan_engine_mcp.utils.system_summaries import detect_system_engine_families, extract_asm2d_performance, extract_madm1_performance, extract_reactor_geometry
        engine_families = detect_system_engine_families(system)
        summary_payload: Dict[str, Any] = {'geometry': extract_reactor_geometry(system)}
        influent_id = influent_streams[0].ID if influent_streams else None
        effluent_id = effluent_streams[0].ID if effluent_streams else None
        biogas_id = biogas_streams[0].ID if biogas_streams else None
        if engine_families.get('has_asm2d') and influent_id and effluent_id:
            summary_payload['asm2d'] = extract_asm2d_performance(system, influent_id=influent_id, effluent_id=effluent_id)
        if engine_families.get('has_madm1') and influent_id and effluent_id and biogas_id:
            summary_payload['madm1'] = extract_madm1_performance(system, influent_id=influent_id, effluent_id=effluent_id, biogas_id=biogas_id)
        if summary_payload:
            results['per_engine_summaries'] = summary_payload
    except Exception as e:
        logger.warning(f'Failed to attach system summaries: {e}')
    try:
        from qsdsan_engine_mcp.utils.analysis.process_diagnostics import capture_system_process_health
        process_health = capture_system_process_health(system)
        if process_health is not None:
            results['process_health'] = process_health
    except Exception as e:
        logger.debug('process_diagnostics capture skipped: %s', e)
    return results

def _export_stream_state(system: 'System', export_path: Path, model_type: str, effluent_stream_ids: Optional[List[str]]=None) -> None:
    """Export final effluent state as StreamState JSON.

    Args:
        system: Completed QSDsan System
        export_path: Path to write JSON file
        model_type: Process model type for component definitions
        effluent_stream_ids: Specific effluent stream IDs to export
    """
    if effluent_stream_ids:
        effluent_streams = [s for s in system.streams if s and s.ID in effluent_stream_ids]
    else:
        effluent_streams = [s for s in system.streams if s and 'effluent' in s.ID.lower()]
    if not effluent_streams:
        raise ValueError('No effluent stream found to export')
    stream = effluent_streams[0]
    stream_state = from_qsdsan_stream(stream, model_type)
    with open(export_path, 'w') as f:
        json.dump(stream_state.model_dump(exclude_none=True), f, indent=2)

def _extract_stream_states(system: 'System') -> Dict[str, Dict[str, Any]]:
    """Extract final canonical stream-state payloads for downstream handoff.

    QSDsan reports component concentrations through a mg/L API. The public
    export contract is catalog-defined, so mADM1/ADM1 stream artifacts are
    persisted as kg/m3 with values divided by 1000 before serialization.
    """
    result: Dict[str, Dict[str, Any]] = {}
    for stream in system.streams:
        if not stream:
            continue
        try:
            flow_m3_d = float(stream.F_vol * 24.0)
        except Exception:
            flow_m3_d = 0.0
        if flow_m3_d <= 0:
            continue
        model_type = _infer_stream_model_type(stream)
        try:
            state = from_qsdsan_stream(stream, model_type)
            result[stream.ID] = state.model_dump(exclude_none=True)
        except Exception as exc:
            logger.warning('Skipped stream-state export for %s: %s', getattr(stream, 'ID', '<unknown>'), exc)
    return result
__all__ = ['compile_system', 'simulate_compiled_system', 'BuildInfo']
