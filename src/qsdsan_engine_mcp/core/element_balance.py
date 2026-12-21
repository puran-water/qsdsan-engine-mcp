"""Conservative tracer transport for one mixed liquid boundary, independent of ASM/ADM kinetics.

A phase split is an input, never inferred from a total-metal assay. See
docs/element-balance.md for assumptions, provenance and integration semantics.
"""
from __future__ import annotations
import hashlib
import json
import math
from typing import Annotated
from pydantic import BaseModel, ConfigDict, Field, model_validator
from qsdsan_engine_mcp.core.mo_reference import MoReference, mo_screen
Amount = Annotated[float, Field(ge=0, strict=True, allow_inf_nan=False)]
Positive = Annotated[float, Field(gt=0, strict=True, allow_inf_nan=False)]
Name = Annotated[str, Field(min_length=1, pattern='\\S')]

class _Input(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

class Range(_Input):
    low: Amount
    high: Amount

    @model_validator(mode='after')
    def ordered(self):
        if self.low > self.high:
            raise ValueError('low exceeds high')
        return self
Value = Amount | Range

class Pools(_Input):
    dissolved: Value
    particulate: Value

class NetPulse(_Input):
    """Signed point addition minus displacement, e.g. low-solute seed liquid."""
    dissolved: Annotated[float, Field(strict=True, allow_inf_nan=False)]
    particulate: Annotated[float, Field(strict=True, allow_inf_nan=False)]

class PairedAssays(_Input):
    """Same interval feed composite or same endpoint mixed-liquor specimen."""
    feed_tkn_mg_n_l: Amount | None = None
    feed_ammonia_mg_n_l: Amount | None = None
    end_tss_mg_l: Amount | None = None
    end_vss_mg_l: Amount | None = None
    end_solids_element_mg_kg: Value | None = None

    def evaluate(self, step):
        result = {'tkn_consistent': None, 'solids_consistent': None, 'unavailable': {}}
        missing = result['unavailable']
        if self.feed_tkn_mg_n_l is None or self.feed_ammonia_mg_n_l is None:
            missing['non_ammonia_tkn'] = 'requires paired feed TKN and ammonia'
        else:
            n = self.feed_tkn_mg_n_l - self.feed_ammonia_mg_n_l
            result.update(non_ammonia_tkn_mg_n_l=n, tkn_consistent=n >= 0, non_ammonia_tkn_input_kg_n_d=n * step.feed_m3_d / 1000)
        scale = step.end_volume_m3 / 1000
        if self.end_vss_mg_l is not None:
            result['vss_kg'] = self.end_vss_mg_l * scale
        if self.end_tss_mg_l is not None:
            result['tss_kg'] = self.end_tss_mg_l * scale
        if self.end_tss_mg_l is None or self.end_vss_mg_l is None:
            missing['fixed_ss'] = 'requires paired TSS and VSS'
        else:
            fixed = self.end_tss_mg_l - self.end_vss_mg_l
            result.update(fixed_ss_kg=fixed * scale, solids_consistent=fixed >= 0, vss_tss=self.end_vss_mg_l / self.end_tss_mg_l if self.end_tss_mg_l else None)
        if self.end_solids_element_mg_kg is None or not self.end_tss_mg_l:
            missing['observed_particulate_g'] = 'requires positive TSS and a dry solids assay'
        elif result['solids_consistent'] is False:
            missing['observed_particulate_g'] = 'VSS exceeds TSS'
        else:
            result['observed_particulate_g'] = _range(*(result['tss_kg'] * x / 1000 for x in _bounds(self.end_solids_element_mg_kg)))
        return result

class Partition(_Input):
    """Same-specimen bounds in grams of element. No transport or rate fitting."""
    source: Name
    target: Name
    labile_ug_l: Value | None = None
    extracellular_g: Value | None = None
    intracellular_g: Value | None = None
    other_cellular_g: Value | None = None
    quota_mg_per_kg_active_dry: Value | None = None
    quota_source: Name | None = None

    @model_validator(mode='after')
    def quota_basis(self):
        q = self.quota_mg_per_kg_active_dry
        if (q is None) != (self.quota_source is None) or (q is not None and (not 0 < _bounds(q)[0] <= _bounds(q)[1] <= 1000000.0)):
            raise ValueError('active dry quota requires a positive bounds up to 1e6 mg/kg and independent quota_source')
        return self

    def evaluate(self, step, row):
        result = {'source': self.source, 'target': self.target, 'unavailable': {}, 'basis': 'endpoint_assays_only', 'uptake_inferred': False}
        missing = result['unavailable']
        dissolved = step.observed_dissolved_end_ug_l
        if dissolved is None or self.labile_ug_l is None:
            missing['labile_g'] = 'requires paired dissolved and labile measurements'
        else:
            dlo, dhi = _bounds(dissolved)
            llo, lhi = _bounds(self.labile_ug_l)
            scale = step.end_volume_m3 / 1000
            if llo > dhi:
                raise ValueError(f'{step.label}: labile minimum exceeds dissolved maximum')
            result['labile_g'] = _range(llo * scale, min(lhi, dhi) * scale)
            result['nonlabile_g'] = _range(max(0, dlo - lhi) * scale, (dhi - llo) * scale)
        paired = row.get('paired_assays', {})
        particulate = paired.get('observed_particulate_g')
        if particulate is None:
            missing['intracellular_g'] = 'requires paired dry solids and TSS'
            return result
        p, P = (particulate['low'], particulate['high'])
        solids_g = 1000 * paired['tss_kg']

        def intersect(lo, hi, scale, why):
            if lo > hi + 8 * math.ulp(scale):
                raise ValueError(f'{step.label}: {why}')
            return max(lo, hi)
        intersect(P, solids_g, solids_g, 'reported particulate metal exceeds total solids')
        e, E = _bounds(self.extracellular_g) if self.extracellular_g is not None else (0, P)
        i, I = _bounds(self.intracellular_g) if self.intracellular_g is not None else (0, P)
        r, R = _bounds(self.other_cellular_g) if self.other_cellular_g is not None else (0, P)
        i, I = (max(i, p - E, r), min(I, P - e))
        I = intersect(i, I, P, 'incompatible intracellular and particulate bounds')
        a, A = (max(0, i - R), max(0, I - r))
        if self.quota_mg_per_kg_active_dry is None:
            missing['active_dry_kg'] = 'requires independent quota for active target biomass'
        else:
            q, Q = _bounds(self.quota_mg_per_kg_active_dry)
            f = Q / 1000000.0
            reason = 'active biomass and non-target metal exceed total solids'
            if f < 1:
                room = max(0, solids_g - p) * f / (1 - f)
                I = min(I, R + room, R + f * (solids_g - e - R) if R < I else I)
                I = intersect(i, I, max(P, solids_g * f), reason)
                A = min(A, I - r, room, f * (solids_g - e - r))
                A = intersect(a, A, max(P, solids_g * f), reason)
            reserve = max(0, p - A, e + max(r, i - A))
            low = 1000 * a / Q
            high = min((solids_g - reserve) / 1000, 1000 * A / q)
            result['active_dry_kg'] = _range(low, intersect(low, high, paired['tss_kg'], reason))
            result['quota_source'] = self.quota_source
        result['intracellular_g'] = _range(i, I)
        result['active_target_metal_g'] = _range(a, A)
        return result

class Interval(_Input):
    partition: Partition | None = None
    label: Name
    days: Positive
    end_volume_m3: Positive
    feed_m3_d: Amount
    mixed_out_m3_d: Amount
    particulate_rejection: Annotated[Amount, Field(le=1)]
    feed_ug_l: Pools
    pulse_g: NetPulse | Pools | None = None
    supplemental_g_d: Pools
    mo_reference: MoReference | None = None
    paired_assays: PairedAssays | None = None
    observed_dissolved_end_ug_l: Value | None = None

class Series(_Input):
    source: Name
    initial_volume_m3: Positive
    initial_g: Pools
    initial_mo_ceiling_g: Amount | None = None
    intervals: list[Interval] = Field(min_length=1)

def _bounds(x):
    return (x.low, x.high) if isinstance(x, Range) else (x, x)

def _range(low, high):
    if not math.isfinite(low) or not math.isfinite(high) or low > high:
        raise ValueError('element balance overflow')
    return {'low': low, 'high': high}

def _retention(v0, v1, dt, out):
    """Exact mass carry and integrated constant-load coefficient for linear V(t)."""
    if out == 0:
        return (1.0, dt)
    dv = (v1 - v0) / dt
    h = dt / v0 if v1 == v0 else math.log1p((v1 - v0) / v0) / dv
    k = out + dv
    gain = h if k == 0 else -math.expm1(-k * h) / k
    return (math.exp(-out * h), v1 * gain)

def _series(s: Series):
    v = s.initial_volume_m3
    stock = {p: _bounds(getattr(s.initial_g, p)) for p in Pools.model_fields}
    rows = []
    track_mo = any((step.mo_reference for step in s.intervals)) or s.initial_mo_ceiling_g is not None
    ceiling = sum((x[1] for x in stock.values()))
    if s.initial_mo_ceiling_g is not None:
        if s.initial_mo_ceiling_g < ceiling:
            raise ValueError('initial_mo_ceiling_g below initial high stock')
        ceiling = s.initial_mo_ceiling_g
    for step in s.intervals:
        end, dt = (step.end_volume_m3, step.days)
        filtrate = step.feed_m3_d - step.mixed_out_m3_d - (end - v) / dt
        if filtrate < -1e-09:
            raise ValueError(f'{step.label}: negative filtrate, missing inflow or inconsistent volumes')
        filtrate = max(0.0, filtrate)
        row = {'label': step.label, 'filtrate_m3_d': filtrate}
        high_load = high_pulse = 0.0
        for phase, start in stock.items():
            passage = 1.0 if phase == 'dissolved' else 1 - step.particulate_rejection
            out = step.mixed_out_m3_d + filtrate * passage
            carry, gain = _retention(v, end, dt, out)
            feed = _bounds(getattr(step.feed_ug_l, phase))
            extra = _bounds(getattr(step.supplemental_g_d, phase))
            load = [c * step.feed_m3_d / 1000 + a for c, a in zip(feed, extra)]
            pulse = _bounds(getattr(step.pulse_g, phase)) if step.pulse_g else (0, 0)
            high_load += load[1]
            high_pulse += pulse[1]
            charged = [m + p for m, p in zip(start, pulse)]
            if min(charged) < 0:
                raise ValueError(f'{step.label}: {phase} displacement exceeds available stock')
            final = [m * carry + l * gain for m, l in zip(charged, load)]
            exports = [m * (1 - carry) + l * (dt - gain) for m, l in zip(charged, load)]
            if min(exports) < -1e-09 or gain > dt * (1 + 1e-10):
                raise ValueError(f'{step.label}: unstable transport integral')
            stock[phase] = final
            row[phase] = {'start_g': _range(*start), 'net_pulse_g': _range(*pulse), 'input_g': _range(*(max(0, p) + l * dt for p, l in zip(pulse, load))), 'export_g': _range(*(max(0.0, x) + max(0, -p) for p, x in zip(pulse, exports))), 'end_g': _range(*final), 'end_ug_l': _range(*(m * 1000 / end for m in final))}
        row['total_end_g'] = _range(*(sum(pair) for pair in zip(*stock.values())))
        if step.observed_dissolved_end_ug_l is not None:
            low, high = _bounds(step.observed_dissolved_end_ug_l)
            expected = row['dissolved']['end_ug_l']
            row['observed_minus_transport_ug_l'] = _range(low - expected['high'], high - expected['low'])
        if step.paired_assays is not None:
            observed = step.paired_assays.evaluate(step)
            row['paired_assays'] = observed
            if 'observed_particulate_g' in observed:
                actual = observed['observed_particulate_g']
                expected = row['particulate']['end_g']
                row['observed_minus_transport_particulate_g'] = _range(actual['low'] - expected['high'], actual['high'] - expected['low'])
        if track_mo:
            effective = step.mixed_out_m3_d + filtrate * (1 - step.particulate_rejection)
            carry, gain = _retention(v, end, dt, effective)
            ceiling = max(row['total_end_g']['high'], (ceiling + high_pulse) * carry + high_load * gain)
            row['max_retained_mo_g'] = ceiling
            if step.mo_reference is not None:
                lower = _bounds(step.observed_dissolved_end_ug_l)[0] if step.observed_dissolved_end_ug_l is not None else 0.0
                row['mo_reference'] = mo_screen(step.mo_reference, row, ceiling, end, lower)
        if step.partition is not None:
            part = row['partition'] = step.partition.evaluate(step, row)
            current = part.get('intracellular_g')
            prev = rows[-1].get('partition', {}).get('intracellular_g') if rows else None
            if current and prev:
                part['intracellular_change_g_d'] = _range((current['low'] - prev['high']) / dt, (current['high'] - prev['low']) / dt)
        rows.append(row)
        v = end
    return {'intervals': rows, 'restart': {**({'initial_mo_ceiling_g': ceiling} if track_mo else {}), 'initial_volume_m3': v, 'initial_g': {p: _range(*a) for p, a in stock.items()}}}

def element_balance(request, *, duration_days=None):
    """Evaluate independent element histories. Validate against actual replay hydraulics when known."""
    if not isinstance(request, dict) or not request:
        raise ValueError('element_balance must map element names to histories')
    supplied, result = ({}, {})
    for name, raw in request.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError('element name must be nonempty')
        s = Series.model_validate(raw)
        labels = [i.label for i in s.intervals]
        if len(set(labels)) != len(labels):
            raise ValueError(f'{name}: duplicate interval label')
        if duration_days is not None and (not math.isclose(math.fsum((i.days for i in s.intervals)), duration_days, abs_tol=1e-09)):
            raise ValueError(f'{name}: duration does not match simulation')
        if name != 'Mo' and (s.initial_mo_ceiling_g is not None or any((i.mo_reference for i in s.intervals))):
            raise ValueError('Mo reference requires the element key Mo')
        supplied[name] = s.model_dump()
        if s.initial_mo_ceiling_g is None:
            del supplied[name]['initial_mo_ceiling_g']
        for interval in supplied[name]['intervals']:
            if interval['partition'] is None:
                del interval['partition']
            if interval['mo_reference'] is None:
                del interval['mo_reference']
        result[name] = _series(s)
    json.dumps(result, allow_nan=False)
    digest = hashlib.sha256(json.dumps(supplied, sort_keys=True, allow_nan=False).encode()).hexdigest()
    return {'basis': 'conservative_two_phase_v1', 'kinetics_changed': False, 'hydraulics': 'caller_supplied', 'input_sha256': digest, 'inputs': supplied, 'elements': result}

def _mineral_iron(components, concentrations, volume_m3):
    """Native ASM minerals are a subset of the particulate ledger, never another input."""
    ids = set(components.IDs)
    pairs = [pair for pair in (('X_FeOH', 'X_FePO4'), ('X_MeOH', 'X_MeP')) if ids.issuperset(pair)]
    if len(pairs) != 1:
        return {'status': 'unavailable', 'reason': 'no unique native ASM iron mineral pair'}
    parts = {}
    for key in pairs[0]:
        cmp = components[key]
        atoms = getattr(cmp, 'atoms', None) or {}
        mw = getattr(cmp, 'chem_MW', None)
        mass = getattr(cmp, 'i_mass', None)
        if not all((x and math.isfinite(x) and (x > 0) for x in (atoms.get('Fe'), mw, mass))):
            return {'status': 'unavailable', 'reason': f'missing Fe formula or mass basis for {key}'}
        parts[key] = concentrations[key] * mass * atoms['Fe'] * 55.845 / mw
    total = sum(parts.values())
    return {'status': 'modelled', 'by_component_mg_Fe_l': parts, 'total_mg_Fe_l': total, 'mineral_Fe_g': None if volume_m3 is None else total * volume_m3, 'accounting': 'included within particulate Fe, never added to tracer stock'}

def reconcile_iron(interval, inventory):
    """Compare like-for-like basin stocks only. A stream is not an inventory."""
    native = inventory.get('native_mineral_iron', {})
    mass = native.get('mineral_Fe_g')
    if mass is None:
        return {'status': 'unavailable', 'reason': 'need native mineral Fe and matched basin volume'}
    total = interval['particulate']['end_g']
    return {'status': 'screening', 'native_mineral_Fe_g': mass, 'particulate_transport_less_native_g': _range(total['low'] - mass, total['high'] - mass)}

def nitrogen_solids(components, concentrations, volume_m3=None):
    """Compiled-component inventory. All input concentrations on native mg/L bases.

    Report non-ammonia N outside the listed inorganic species separately. Includes
    mineral-bound N where represented. Never label that difference biodegradable.
    """
    tss = vss = other = ammonia = 0.0
    if volume_m3 is not None and (not math.isfinite(volume_m3) or volume_m3 <= 0):
        raise ValueError('volume_m3 must be positive and finite')
    ids = tuple(components.IDs)
    if not set(ids).intersection({'S_NH4', 'S_NH', 'S_IN'}):
        return {'status': 'unavailable', 'reason': 'no recognized ammonia state'}
    exclude = {'S_N2', 'S_NO2', 'S_NO3', 'S_NO', 'S_N2O', 'S_NH2OH'}
    for key in ids:
        if key == 'H2O':
            continue
        if key not in concentrations:
            return {'status': 'unavailable', 'reason': f'missing concentration for {key}'}
        c = float(concentrations[key])
        if not math.isfinite(c) or c < 0:
            return {'status': 'unavailable', 'reason': f'invalid concentration for {key}'}
        cmp = components[key]
        if cmp.particle_size == 'Dissolved gas':
            continue
        if key in {'S_NH4', 'S_NH', 'S_IN'}:
            ammonia += c * cmp.i_N
        elif key not in exclude:
            other += c * cmp.i_N
        if cmp.particle_size == 'Particulate':
            mass = c * cmp.i_mass
            tss += mass
            vss += mass * cmp.f_Vmass_Totmass
    values = {'TSS': tss, 'VSS': vss, 'fixed_SS': tss - vss, 'ammonia_N': ammonia, 'other_N_excluding_NOx_N2_N2O_NO_NH2OH': other}
    if not all((math.isfinite(x) and x >= 0 for x in values.values())):
        return {'status': 'unavailable', 'reason': 'invalid component projection'}
    result = {'status': 'modelled', 'mg_l': values, 'VSS_TSS': vss / tss if tss else None}
    result['native_mineral_iron'] = _mineral_iron(components, concentrations, volume_m3)
    if volume_m3 is not None:
        result['kg'] = {k: v * volume_m3 / 1000 for k, v in values.items()}
    return result

def stream_inventory(stream):
    """Use native component mass flows (kg/h) and liquid flow (m3/h)."""
    if not hasattr(getattr(stream, 'components', None), 'IDs'):
        return {'status': 'unavailable', 'reason': 'no component set'}
    if not math.isfinite(stream.F_vol) or stream.F_vol <= 0:
        return {'status': 'unavailable', 'reason': 'no positive liquid flow'}
    cmps = stream.components
    values = {k: float(stream.imass[k]) * 1000 / stream.F_vol for k in cmps.IDs}
    return nitrogen_solids(cmps, values)

def replay_balance(request, steps):
    """Bind assays to the selected replay by exact interval label. No guessed gaps."""
    if not isinstance(request, dict) or not request or (not steps):
        raise ValueError('element_history needs named elements and a nonempty replay')
    data = {}
    for name, raw in request.items():
        if not isinstance(raw, dict) or set(raw) - {'initial_mo_ceiling_g'} != {'source', 'initial_g', 'assays'}:
            raise ValueError(f'{name}: expected source, initial_g and assays')
        assays = raw['assays']
        if not isinstance(assays, dict) or set(assays) != {x['label'] for x in steps}:
            raise ValueError(f'{name}: assay labels must exactly cover the selected replay')
        intervals = []
        for step in steps:
            label = step['label']
            a = assays[label]
            if not isinstance(a, dict) or set(a).intersection(step):
                raise ValueError(f'{name}: invalid assay or hydraulic override at {label}')
            if step.get('seed') and a.get('pulse_g') is None:
                raise ValueError(f'{name}: state net seed pulse_g at {label}')
            if intervals and (not math.isclose(intervals[-1]['end_volume_m3'], step['start_volume_m3'])):
                raise ValueError(f'discontinuous replay volume at {label}')
            intervals.append({**a, **{k: v for k, v in step.items() if k not in ('seed', 'start_volume_m3')}})
        data[name] = {'source': raw['source'], 'initial_g': raw['initial_g'], 'initial_mo_ceiling_g': raw.get('initial_mo_ceiling_g'), 'initial_volume_m3': steps[0]['start_volume_m3'], 'intervals': intervals}
    report = element_balance(data)
    report['hydraulics'] = 'replay'
    return report
