"""
Aerobic stream analysis for ASM2d (Activated Sludge Model 2d) simulation.

Provides:
- analyze_aerobic_stream() - Analyze influent/effluent for ASM2d
- analyze_aerobic_performance() - Calculate removal efficiencies
- calculate_nitrogen_removal() - TN, NH4, NO3 removal metrics
- calculate_phosphorus_removal() - TP, PO4 removal metrics
- calculate_srt() - Solids Retention Time
- calculate_hrt() - Hydraulic Retention Time
"""
import logging
from typing import Dict, Any, Optional, List
from qsdsan_engine_mcp.models.asm2d import DEFAULT_ASM2D_KWARGS, DEFAULT_DOMESTIC_WW
from qsdsan_engine_mcp.utils.srt_control import calculate_srt as controller_calculate_srt, get_retained_biomass
from .common import get_component_conc_kg_m3, get_component_conc_mg_L, calculate_removal_efficiency, calculate_mass_flow, analyze_stream_basics, _HOURS_PER_DAY
logger = logging.getLogger(__name__)
ASM2D_COMPONENTS = ('S_O2', 'S_F', 'S_A', 'S_I', 'S_NH4', 'S_N2', 'S_NO3', 'S_PO4', 'S_ALK', 'X_I', 'X_S', 'X_H', 'X_PAO', 'X_PP', 'X_PHA', 'X_AUT', 'H2O')
ASM2D_BIOMASS_IDS = ('X_H', 'X_PAO', 'X_AUT')

def analyze_aerobic_stream(stream, include_components: bool=False) -> Dict[str, Any]:
    """
    Analyze liquid stream for ASM2d model.

    Parameters
    ----------
    stream : WasteStream
        Liquid stream (influent or effluent)
    include_components : bool
        Include all component concentrations

    Returns
    -------
    dict
        Stream metrics including nitrogen, phosphorus, and biomass
    """
    result = analyze_stream_basics(stream, include_components=include_components)
    if not result.get('success', False):
        return result
    try:
        result['nitrogen'] = {'NH4_mg_N_L': get_component_conc_mg_L(stream, 'S_NH4') or 0.0, 'NO3_mg_N_L': get_component_conc_mg_L(stream, 'S_NO3') or 0.0, 'N2_mg_N_L': get_component_conc_mg_L(stream, 'S_N2') or 0.0}
        if hasattr(stream, 'TKN'):
            result['nitrogen']['TKN_mg_N_L'] = stream.TKN
        result['phosphorus'] = {'PO4_mg_P_L': get_component_conc_mg_L(stream, 'S_PO4') or 0.0, 'PP_mg_P_L': get_component_conc_mg_L(stream, 'X_PP') or 0.0, 'PHA_mg_COD_L': get_component_conc_mg_L(stream, 'X_PHA') or 0.0}
        result['biomass'] = {'X_H_mg_COD_L': get_component_conc_mg_L(stream, 'X_H') or 0.0, 'X_PAO_mg_COD_L': get_component_conc_mg_L(stream, 'X_PAO') or 0.0, 'X_AUT_mg_COD_L': get_component_conc_mg_L(stream, 'X_AUT') or 0.0}
        result['biomass']['total_mg_COD_L'] = sum(result['biomass'].values())
        result['substrate'] = {'S_F_mg_COD_L': get_component_conc_mg_L(stream, 'S_F') or 0.0, 'S_A_mg_COD_L': get_component_conc_mg_L(stream, 'S_A') or 0.0, 'X_S_mg_COD_L': get_component_conc_mg_L(stream, 'X_S') or 0.0}
        do = get_component_conc_mg_L(stream, 'S_O2')
        if do is not None:
            result['DO_mg_L'] = do
    except Exception as e:
        logger.warning(f'Error adding ASM2d metrics: {e}')
    return result

def calculate_nitrogen_removal(inf_stream, eff_stream) -> Dict[str, Any]:
    """
    Calculate nitrogen removal metrics.

    Parameters
    ----------
    inf_stream : WasteStream
        Influent stream
    eff_stream : WasteStream
        Effluent stream

    Returns
    -------
    dict
        Nitrogen removal metrics including TN, NH4, nitrification efficiency
    """
    try:
        nh4_in = get_component_conc_mg_L(inf_stream, 'S_NH4') or 0.0
        nh4_out = get_component_conc_mg_L(eff_stream, 'S_NH4') or 0.0
        no3_in = get_component_conc_mg_L(inf_stream, 'S_NO3') or 0.0
        no3_out = get_component_conc_mg_L(eff_stream, 'S_NO3') or 0.0
        n2_out = get_component_conc_mg_L(eff_stream, 'S_N2') or 0.0
        tkn_in = inf_stream.TKN if hasattr(inf_stream, 'TKN') else nh4_in
        tkn_out = eff_stream.TKN if hasattr(eff_stream, 'TKN') else nh4_out
        tn_in = tkn_in + no3_in
        tn_out = tkn_out + no3_out
        nh4_removal = calculate_removal_efficiency(nh4_in, nh4_out)
        tn_removal = calculate_removal_efficiency(tn_in, tn_out)
        nh4_nitrified = nh4_in - nh4_out
        nitrification_eff = nh4_nitrified / nh4_in * 100 if nh4_in > 0 else 0.0
        no3_produced = max(0, nh4_nitrified)
        no3_denitrified = max(0, no3_produced - (no3_out - no3_in))
        denitrification_eff = no3_denitrified / no3_produced * 100 if no3_produced > 0 else 0.0
        return {'success': True, 'influent': {'NH4_mg_N_L': nh4_in, 'NO3_mg_N_L': no3_in, 'TKN_mg_N_L': tkn_in, 'TN_mg_N_L': tn_in}, 'effluent': {'NH4_mg_N_L': nh4_out, 'NO3_mg_N_L': no3_out, 'TKN_mg_N_L': tkn_out, 'TN_mg_N_L': tn_out, 'N2_mg_N_L': n2_out}, 'removal': {'NH4_removal_pct': nh4_removal, 'TN_removal_pct': tn_removal, 'nitrification_efficiency_pct': nitrification_eff, 'denitrification_efficiency_pct': denitrification_eff}}
    except Exception as e:
        logger.error(f'Error calculating nitrogen removal: {e}')
        return {'success': False, 'error': str(e)}

def calculate_phosphorus_removal(inf_stream, eff_stream) -> Dict[str, Any]:
    """
    Calculate phosphorus removal metrics.

    Parameters
    ----------
    inf_stream : WasteStream
        Influent stream
    eff_stream : WasteStream
        Effluent stream

    Returns
    -------
    dict
        Phosphorus removal metrics including TP, PO4, EBPR indicators
    """
    try:
        po4_in = get_component_conc_mg_L(inf_stream, 'S_PO4') or 0.0
        po4_out = get_component_conc_mg_L(eff_stream, 'S_PO4') or 0.0
        pp_in = get_component_conc_mg_L(inf_stream, 'X_PP') or 0.0
        pp_out = get_component_conc_mg_L(eff_stream, 'X_PP') or 0.0
        pao_out = get_component_conc_mg_L(eff_stream, 'X_PAO') or 0.0
        pha_out = get_component_conc_mg_L(eff_stream, 'X_PHA') or 0.0
        tp_in = po4_in + pp_in * 0.3
        tp_out = po4_out + pp_out * 0.3
        po4_removal = calculate_removal_efficiency(po4_in, po4_out)
        tp_removal = calculate_removal_efficiency(tp_in, tp_out)
        ebpr_active = pao_out > 50 and pp_out > 10
        return {'success': True, 'influent': {'PO4_mg_P_L': po4_in, 'TP_mg_P_L': tp_in}, 'effluent': {'PO4_mg_P_L': po4_out, 'TP_mg_P_L': tp_out, 'PP_mg_P_L': pp_out, 'PAO_mg_COD_L': pao_out, 'PHA_mg_COD_L': pha_out}, 'removal': {'PO4_removal_pct': po4_removal, 'TP_removal_pct': tp_removal}, 'ebpr': {'active': ebpr_active, 'PAO_biomass_mg_COD_L': pao_out, 'PP_storage_mg_P_L': pp_out}}
    except Exception as e:
        logger.error(f'Error calculating phosphorus removal: {e}')
        return {'success': False, 'error': str(e)}

def calculate_srt(system, was_stream) -> Dict[str, Any]:
    """
    Calculate Solids Retention Time (SRT) for aerobic system.

    SRT = Total biomass in system / Biomass leaving in WAS

    Parameters
    ----------
    system : qsdsan.System
        QSDsan system
    was_stream : WasteStream
        Waste Activated Sludge stream

    Returns
    -------
    dict
        SRT calculation with breakdown
    """
    try:
        biomass_ids = list(ASM2D_BIOMASS_IDS)
        biomass_ids_tuple = tuple(biomass_ids)
        srt_days = controller_calculate_srt(system=system, wastage_streams=[was_stream] if was_stream is not None else None, biomass_IDs=biomass_ids, model_type='ASM2d')
        total_biomass_kg = get_retained_biomass(system=system, biomass_IDs=biomass_ids, model_type='ASM2d') / 1000.0
        reactor_volumes = {}
        for unit in getattr(system, 'units', []):
            if hasattr(unit, 'V_max') and getattr(unit, 'V_max', None) is not None:
                reactor_volumes[unit.ID] = unit.V_max
        was_biomass_kg_d = 0.0
        if was_stream is not None and hasattr(was_stream, 'composite') and hasattr(was_stream, 'F_vol') and (was_stream.F_vol > 0):
            was_biomass_kg_d = was_stream.composite('solids', subgroup=biomass_ids_tuple) * was_stream.F_vol * _HOURS_PER_DAY / 1000.0
        return {'success': True, 'SRT_days': srt_days, 'total_biomass_kg': total_biomass_kg, 'was_biomass_kg_d': was_biomass_kg_d, 'reactor_volumes_m3': reactor_volumes}
    except Exception as e:
        logger.error(f'Error calculating SRT: {e}')
        return {'success': False, 'error': str(e)}

def calculate_hrt(system, influent_stream) -> Dict[str, Any]:
    """
    Calculate Hydraulic Retention Time (HRT) for aerobic system.

    HRT = Total volume / Influent flow

    Parameters
    ----------
    system : qsdsan.System
        QSDsan system
    influent_stream : WasteStream
        Influent stream

    Returns
    -------
    dict
        HRT calculation with breakdown by zone
    """
    try:
        total_volume = 0.0
        zone_volumes = {'anoxic': 0.0, 'aerobic': 0.0, 'mbr': 0.0}
        for unit in system.units:
            if hasattr(unit, 'V_max'):
                V = unit.V_max
                total_volume += V
                if hasattr(unit, 'aeration'):
                    if unit.aeration is None or unit.aeration == 0:
                        zone_volumes['anoxic'] += V
                    elif 'MBR' in unit.ID.upper():
                        zone_volumes['mbr'] += V
                    else:
                        zone_volumes['aerobic'] += V
                elif 'MBR' in unit.ID.upper():
                    zone_volumes['mbr'] += V
        flow_m3_d = influent_stream.F_vol * _HOURS_PER_DAY if hasattr(influent_stream, 'F_vol') else 0
        hrt_hours = total_volume / flow_m3_d * 24 if flow_m3_d > 0 else 0
        return {'success': True, 'HRT_hours': hrt_hours, 'HRT_days': hrt_hours / 24, 'total_volume_m3': total_volume, 'zone_volumes_m3': zone_volumes, 'flow_m3_d': flow_m3_d}
    except Exception as e:
        logger.error(f'Error calculating HRT: {e}')
        return {'success': False, 'error': str(e)}

def analyze_aerobic_performance(inf_stream, eff_stream, system=None, was_stream=None) -> Dict[str, Any]:
    """
    Comprehensive aerobic MBR performance analysis.

    Parameters
    ----------
    inf_stream : WasteStream
        Influent stream
    eff_stream : WasteStream
        Effluent stream
    system : qsdsan.System, optional
        QSDsan system (for SRT/HRT)
    was_stream : WasteStream, optional
        Waste activated sludge stream (for SRT)

    Returns
    -------
    dict
        Comprehensive performance metrics
    """
    try:
        cod_in = inf_stream.COD if hasattr(inf_stream, 'COD') else 0
        cod_out = eff_stream.COD if hasattr(eff_stream, 'COD') else 0
        cod_removal = calculate_removal_efficiency(cod_in, cod_out)
        bod_in = inf_stream.BOD if hasattr(inf_stream, 'BOD') else None
        bod_out = eff_stream.BOD if hasattr(eff_stream, 'BOD') else None
        bod_removal = calculate_removal_efficiency(bod_in, bod_out) if bod_in else None
        n_metrics = calculate_nitrogen_removal(inf_stream, eff_stream)
        p_metrics = calculate_phosphorus_removal(inf_stream, eff_stream)
        tss_in = inf_stream.get_TSS() if hasattr(inf_stream, 'get_TSS') else 0
        tss_out = eff_stream.get_TSS() if hasattr(eff_stream, 'get_TSS') else 0
        tss_removal = calculate_removal_efficiency(tss_in, tss_out)
        result = {'success': True, 'cod': {'influent_mg_L': cod_in, 'effluent_mg_L': cod_out, 'removal_pct': cod_removal}, 'tss': {'influent_mg_L': tss_in, 'effluent_mg_L': tss_out, 'removal_pct': tss_removal}, 'nitrogen': n_metrics if n_metrics.get('success') else {'error': n_metrics.get('error')}, 'phosphorus': p_metrics if p_metrics.get('success') else {'error': p_metrics.get('error')}}
        if bod_removal is not None:
            result['bod'] = {'influent_mg_L': bod_in, 'effluent_mg_L': bod_out, 'removal_pct': bod_removal}
        if system is not None:
            hrt = calculate_hrt(system, inf_stream)
            result['hrt'] = hrt if hrt.get('success') else {'error': hrt.get('error')}
            if was_stream is not None:
                srt = calculate_srt(system, was_stream)
                result['srt'] = srt if srt.get('success') else {'error': srt.get('error')}
        return result
    except Exception as e:
        logger.error(f'Error in aerobic performance analysis: {e}')
        return {'success': False, 'error': str(e)}
