"""
Tab PRESUPUESTO — Carrito de cotización, items, margen, PDF.
Migrado desde app.py líneas 9938-10797.
"""
import io as _io_excel
import json as _json
import math
import re
import pandas as pd
import requests as _rq_excel
import streamlit as st
import streamlit.components.v1 as components
from views.layout import render_page_header
from datetime import datetime, timedelta
from repositories.cotizaciones_repo import guardar_cotizacion, generar_numero_unico
from services.cotizacion_service import (aplicar_margen, aplicar_margen_item,
                                         es_categoria_costo_fijo, calcular_estado_label)
from utils.formato import formato_clp, calcular_hash_estado
from utils.telefono import formatear_telefono, _validar_telefono_cliente
from utils.rut import validar_rut, formatear_rut


# ── Iconos SVG inline (estilo Lucide) para reemplazar emoticones ──────────────
_ICON_PATHS_COT = {
    "clipboard": '<rect width="8" height="4" x="8" y="2" rx="1" ry="1"/><path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"/><path d="M12 11h4"/><path d="M12 16h4"/><path d="M8 11h.01"/><path d="M8 16h.01"/>',
    "search": '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>',
    "trash": '<path d="M3 6h18"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/>',
    "plus": '<path d="M5 12h14"/><path d="M12 5v14"/>',
    "paperclip": '<path d="m21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l8.57-8.57A4 4 0 1 1 18 8.84l-8.59 8.57a2 2 0 0 1-2.83-2.83l8.49-8.48"/>',
    "chart": '<line x1="12" x2="12" y1="20" y2="10"/><line x1="18" x2="18" y1="20" y2="4"/><line x1="6" x2="6" y1="20" y2="16"/>',
    "dollar": '<line x1="12" x2="12" y1="2" y2="22"/><path d="M17 5H9.5a3.5 3.5 0 0 0 0 7h5a3.5 3.5 0 0 1 0 7H6"/>',
    "coins": '<circle cx="8" cy="8" r="6"/><path d="M18.09 10.37A6 6 0 1 1 10.34 18"/><path d="M7 6h1v4"/><path d="m16.71 13.88.7.71-2.82 2.82"/>',
    "trending": '<polyline points="22 7 13.5 15.5 8.5 10.5 2 17"/><polyline points="16 7 22 7 22 13"/>',
    # Vendedor planta = credencial de empleado; vendedor freelance = laptop (independiente)
    "planta": '<path d="M16 10h2"/><path d="M16 14h2"/><path d="M6.17 15a3 3 0 0 1 5.66 0"/><circle cx="9" cy="11" r="2"/><rect x="2" y="5" width="20" height="14" rx="2"/>',
    "freelance": '<path d="M18 5a2 2 0 0 1 2 2v8.526a2 2 0 0 0 .212.897l1.068 2.127a1 1 0 0 1-.9 1.45H3.62a1 1 0 0 1-.9-1.45l1.068-2.127A2 2 0 0 0 4 15.526V7a2 2 0 0 1 2-2z"/><path d="M20.054 15.987H3.946"/>',
}


def _fmt_pct(v) -> str:
    """Margen para mostrar: máx. 3 decimales, sin ceros de cola (35 → '35.0',
    37.5239124 → '37.524'). El valor real se guarda con precisión completa."""
    try:
        s = f"{float(v or 0):.3f}".rstrip('0')
    except (TypeError, ValueError):
        return str(v)
    return s + '0' if s.endswith('.') else s


def _costos_margen_carrito(carrito) -> tuple[float, float]:
    """(costo_base, costo_fijo) del carrito: base = lo que lleva margen (todo menos
    SERVICIOS/VARIOS); fijo = SERVICIOS + VARIOS (a precio real)."""
    base = fijo = 0.0
    for it in carrito or []:
        try:
            v = float(it.get('Cantidad', 0) or 0) * float(it.get('Precio Unitario', 0) or 0)
        except (TypeError, ValueError):
            continue
        if es_categoria_costo_fijo(it.get('Categoria')):
            fijo += v
        else:
            base += v
    return base, fijo


def _margen_para_objetivo(objetivo: float, base: float, fijo: float):
    """Margen % EXACTO para que el subtotal sin IVA = objetivo (margen solo s/ base).
    None si no hay costo base sobre el cual aplicar margen."""
    if base <= 0:
        return None
    return (objetivo - fijo - base) / base * 100.0


@st.fragment
def _panel_margen_fab():
    """Controles del popover de margen (modo % y modo "$ Objetivo").

    Va en @st.fragment: cambiar de modo, escribir el objetivo, usar +/- o un
    atajo de redondeo re-ejecuta SOLO este panel, no toda la página. Solo
    "Aplicar" hace st.rerun() completo (scope app) para recalcular cards/tabla.
    Todo se lee de session_state porque un rerun del fragmento no re-ejecuta
    el código de afuera."""
    _margen_actual = float(st.session_state.get('margen', 0) or 0)
    _mg_modo = st.segmented_control(
        "Modo", ["%", "$ Objetivo"], default="%", key="mg_modo",
        label_visibility="collapsed")
    if _mg_modo != "$ Objetivo":
        # ── Modo clásico: escribir el % ──
        _mg_pop = st.number_input(
            "Margen %", min_value=0.0, max_value=100.0,
            value=float(_margen_actual), step=0.001, format="%.3f",
            key="margen_popover"
        )
        if st.button("Aplicar", key="btn_aplicar_margen", icon=":material/check:",
                     use_container_width=True):
            st.session_state.margen = _mg_pop
            st.session_state.counter += 1
            st.rerun()
    else:
        # ── Modo inverso: escribir el SUBTOTAL SIN IVA y calcular el % ──
        _mg_base, _mg_fijo = _costos_margen_carrito(st.session_state.get('carrito', []))
        _mg_costo = _mg_base + _mg_fijo
        _sub_act = _mg_base * (1 + float(_margen_actual) / 100.0) + _mg_fijo
        # Tope: el subtotal no puede bajar del costo (margen 0%) ni pasar
        # el que da el margen máximo (100%). Se muestra SIEMPRE.
        _sub_min = _mg_costo
        _sub_max = _mg_base * 2.0 + _mg_fijo
        _rng_html = (
            '<div class="ec-mg-obj-range">'
            f'<div><span>Mínimo (0%)</span><b>{formato_clp(_sub_min)}</b></div>'
            f'<div><span>Máximo (100%)</span><b>{formato_clp(_sub_max)}</b></div>'
            '</div>') if _mg_base > 0 else ''
        st.markdown(
            '<div class="ec-mg-obj-act">Subtotal actual'
            f'<b>{formato_clp(_sub_act)}</b></div>' + _rng_html, unsafe_allow_html=True)
        _obj_txt = st.text_input(
            "Subtotal objetivo (sin IVA)", key="mg_obj_txt",
            placeholder="Ej: 9.000.000")
        # Atajos: montos redondos cercanos al subtotal actual.
        if _mg_base > 0 and _sub_act > 0:
            _paso = 100_000 if _sub_act >= 1_000_000 else 10_000
            _f = int(_sub_act // _paso) * _paso
            _cands = []
            for _c in (_f, _f + _paso, _f + 2 * _paso):
                _m_c = _margen_para_objetivo(_c, _mg_base, _mg_fijo)
                if _c > 0 and _m_c is not None and 0 <= _m_c <= 100 and _c not in _cands:
                    _cands.append(_c)
            if _cands:
                st.markdown('<div class="ec-mg-obj-lbl">Redondear a</div>', unsafe_allow_html=True)

                def _set_obj(_v):
                    st.session_state["mg_obj_txt"] = formato_clp(_v).lstrip('$')
                for _c in _cands:
                    st.button(formato_clp(_c), key=f"mg_obj_sc_{_c}", on_click=_set_obj,
                              args=(_c,), use_container_width=True)
        _digs = ''.join(ch for ch in str(_obj_txt or '') if ch.isdigit())
        if _digs:
            _obj = float(int(_digs))
            _m_obj = _margen_para_objetivo(_obj, _mg_base, _mg_fijo)
            if _m_obj is None:
                st.markdown('<div class="ec-mg-obj-warn">No hay costo base sobre el cual '
                            'aplicar margen (solo servicios/varios).</div>', unsafe_allow_html=True)
            elif _m_obj < 0:
                st.markdown('<div class="ec-mg-obj-warn">No puede ser menor a '
                            f'<b>{formato_clp(_mg_costo)}</b>: es el costo sin margen.</div>',
                            unsafe_allow_html=True)
            elif _m_obj > 100:
                st.markdown('<div class="ec-mg-obj-warn">No puede ser mayor a '
                            f'<b>{formato_clp(_mg_base * 2.0 + _mg_fijo)}</b>: requeriría '
                            f'{_fmt_pct(_m_obj)}% de margen (máximo 100%).</div>',
                            unsafe_allow_html=True)
            else:
                _sub_res = _mg_base * (1 + _m_obj / 100.0) + _mg_fijo
                st.markdown(
                    '<div class="ec-mg-obj-res">'
                    f'<div><span>Margen necesario</span><b>{_fmt_pct(_m_obj)}%</b></div>'
                    f'<div><span>Subtotal resultante</span><b>{formato_clp(_sub_res)}</b></div>'
                    '</div>', unsafe_allow_html=True)
                if st.button("Aplicar margen", key="btn_aplicar_margen_obj",
                             icon=":material/check:", use_container_width=True):
                    # Se guarda el % EXACTO (sin redondear) para que el
                    # subtotal cuadre al peso; en pantalla se ve con 3 decimales.
                    st.session_state.margen = float(_m_obj)
                    st.session_state.counter += 1
                    st.rerun()


def _ic_cot(name, color="#0f172a", size=15):
    """SVG inline para títulos de módulos (reemplaza emoticones)."""
    inner = _ICON_PATHS_COT.get(name, "")
    return (
        f'<svg width="{size}" height="{size}" viewBox="0 0 24 24" fill="none" '
        f'stroke="{color}" stroke-width="2" stroke-linecap="round" '
        f'stroke-linejoin="round" style="vertical-align:-2px;margin-right:7px;flex-shrink:0;">'
        f'{inner}</svg>'
    )


def _get_excel_url(supabase_admin):
    """1 query Supabase por sesión para obtener la URL del Excel activo."""
    if 'excel_url_cache' not in st.session_state:
        try:
            resp = supabase_admin.table('excel_versiones').select('archivo_url').eq('activa', True).limit(1).execute()
            st.session_state.excel_url_cache = resp.data[0]['archivo_url'] if resp.data else None
        except:
            st.session_state.excel_url_cache = None
    return st.session_state.excel_url_cache


@st.cache_data(ttl=300, show_spinner=False)
def _descargar_excel(url):
    """Descarga el Excel y parsea TODAS las hojas de una vez. Cache 5 min compartido entre sesiones."""
    try:
        r = _rq_excel.get(url, timeout=15)
        r.raise_for_status()
        xl = pd.ExcelFile(_io_excel.BytesIO(r.content))
        return {s: xl.parse(s) for s in xl.sheet_names}, xl.sheet_names
    except:
        return {}, []


@st.cache_data(ttl=3600, show_spinner=False)
def _excel_local():
    """Parsea el Excel local (fallback). Cache 1 hora."""
    try:
        xl = pd.ExcelFile('cotizador.xlsx')
        return {s: xl.parse(s) for s in xl.sheet_names}, xl.sheet_names
    except:
        return {}, []


def _leer_hoja_excel(nombre_hoja, supabase_admin):
    url = _get_excel_url(supabase_admin)
    sheets, _ = _descargar_excel(url) if url else _excel_local()
    return sheets.get(nombre_hoja, pd.DataFrame())


def _leer_bd_total(supabase_admin):
    df = _leer_hoja_excel("BD Total", supabase_admin)
    try:
        return df[["Item", "P. Unitario real"]]
    except:
        return pd.DataFrame(columns=["Item", "P. Unitario real"])


def _leer_hojas_disponibles(supabase_admin):
    url = _get_excel_url(supabase_admin)
    _, names = _descargar_excel(url) if url else _excel_local()
    return names


@st.cache_data(ttl=300, show_spinner=False)
def _cargar_modelo_cached(nombre_hoja, url):
    """Merge modelo + BD Total. Cache 5 min por (hoja, URL)."""
    try:
        sheets, _ = _descargar_excel(url)
        df_modelo = sheets.get(nombre_hoja, pd.DataFrame())
        df_bd = sheets.get("BD Total", pd.DataFrame())
        df_modelo = df_modelo[["Categorias", "Item", "Cantidad"]].dropna()
        df_modelo = df_modelo[df_modelo["Cantidad"] > 0]
        df_bd = df_bd[["Item", "P. Unitario real"]]
        df_final = df_modelo.merge(df_bd, on="Item", how="left")
        return [
            {"Categoria": r["Categorias"], "Item": r["Item"], "Cantidad": r["Cantidad"],
             "Precio Unitario": r["P. Unitario real"],
             "Subtotal": r["Cantidad"] * r["P. Unitario real"]}
            for _, r in df_final.iterrows()
        ]
    except:
        return []


def cargar_modelo(nombre_hoja, supabase_admin):
    url = _get_excel_url(supabase_admin)
    if url:
        return [dict(i) for i in _cargar_modelo_cached(nombre_hoja, url)]
    sheets, _ = _excel_local()
    try:
        df_modelo = sheets.get(nombre_hoja, pd.DataFrame())
        df_bd = sheets.get("BD Total", pd.DataFrame())
        df_modelo = df_modelo[["Categorias", "Item", "Cantidad"]].dropna()
        df_modelo = df_modelo[df_modelo["Cantidad"] > 0]
        df_bd = df_bd[["Item", "P. Unitario real"]]
        df_final = df_modelo.merge(df_bd, on="Item", how="left")
        return [
            {"Categoria": r["Categorias"], "Item": r["Item"], "Cantidad": r["Cantidad"],
             "Precio Unitario": r["P. Unitario real"],
             "Subtotal": r["Cantidad"] * r["P. Unitario real"]}
            for _, r in df_final.iterrows()
        ]
    except:
        return []


@st.cache_data(ttl=300, show_spinner=False)
def _cargar_categoria_cached(nombre_hoja, categoria, url):
    """Ítems de una categoría desde un modelo. Cache 5 min."""
    try:
        sheets, _ = _descargar_excel(url)
        df_modelo = sheets.get(nombre_hoja, pd.DataFrame())
        df_bd = sheets.get("BD Total", pd.DataFrame())
        df_modelo = df_modelo[["Categorias", "Item", "Cantidad"]].dropna()
        df_modelo = df_modelo[(df_modelo["Cantidad"] > 0) & (df_modelo["Categorias"] == categoria)]
        df_bd = df_bd[["Item", "P. Unitario real"]]
        df_final = df_modelo.merge(df_bd, on="Item", how="left")
        return [
            {"Categoria": r["Categorias"], "Item": r["Item"], "Cantidad": r["Cantidad"],
             "Precio Unitario": r["P. Unitario real"],
             "Subtotal": r["Cantidad"] * r["P. Unitario real"]}
            for _, r in df_final.iterrows()
        ]
    except:
        return []


def cargar_categoria_desde_modelo(nombre_hoja, categoria_objetivo, supabase_admin):
    url = _get_excel_url(supabase_admin)
    if url:
        return [dict(i) for i in _cargar_categoria_cached(nombre_hoja, categoria_objetivo, url)]
    sheets, _ = _excel_local()
    try:
        df_modelo = sheets.get(nombre_hoja, pd.DataFrame())
        df_bd = sheets.get("BD Total", pd.DataFrame())
        df_modelo = df_modelo[["Categorias", "Item", "Cantidad"]].dropna()
        df_modelo = df_modelo[(df_modelo["Cantidad"] > 0) & (df_modelo["Categorias"] == categoria_objetivo)]
        df_bd = df_bd[["Item", "P. Unitario real"]]
        df_final = df_modelo.merge(df_bd, on="Item", how="left")
        return [
            {"Categoria": r["Categorias"], "Item": r["Item"], "Cantidad": r["Cantidad"],
             "Precio Unitario": r["P. Unitario real"],
             "Subtotal": r["Cantidad"] * r["P. Unitario real"]}
            for _, r in df_final.iterrows()
        ]
    except:
        return []


def limpiar_todo():
    st.session_state.carrito = []
    st.session_state.nombre_input = ""
    st.session_state.rut_raw = ""
    st.session_state.rut_display = ""
    st.session_state.rut_valido = False
    st.session_state.rut_mensaje = ""
    st.session_state.correo_input = ""
    st.session_state.telefono_raw = ""
    st.session_state.telefono_valido = False
    st.session_state.telefono_mensaje = ""
    st.session_state.direccion_input = ""
    st.session_state.cliente_comuna = ""
    st.session_state.cliente_region = ""
    st.session_state.proyecto_direccion = ""
    st.session_state.proyecto_comuna = ""
    st.session_state.proyecto_region = ""
    st.session_state.cliente_tipo = "natural"
    st.session_state.cliente_empresa = ""
    st.session_state.cliente_rut_empresa = ""
    st.session_state.rut_empresa_raw = ""
    st.session_state.rut_empresa_display = ""
    st.session_state.rut_empresa_valido = False
    st.session_state.asesor_seleccionado = "Seleccionar asesor"
    st.session_state.correo_asesor = ""
    st.session_state.telefono_asesor = ""
    st.session_state.fecha_inicio = datetime.now().date()
    st.session_state.fecha_termino = (datetime.now() + timedelta(days=15)).date()
    st.session_state.observaciones_input = ""
    st.session_state.plano_adjunto = None
    st.session_state.plano_nombre = ""
    st.session_state.cotizacion_cargada = None
    st.session_state['cotizacion_cargada_estado'] = ''
    st.session_state.cotizacion_seleccionada = None
    st.session_state.margen = 0.0
    st.session_state.mostrar_visor = False
    st.session_state.pdf_actual = None
    st.session_state.pdf_nombre = ""
    st.session_state.numero_en_visor = None
    st.session_state.pdf_url = None
    _c = st.session_state.counter
    st.session_state.counter += 1
    # Delete datos_cliente widget keys so they re-initialize from cleared values
    # without React having to fully unmount/remount the widgets (much faster)
    for _k in [
        f"cliente_tipo_{_c}", f"nombre_input_{_c}", f"correo_input_{_c}",
        f"rut_input_{_c}", f"telefono_input_{_c}",
        f"cliente_empresa_{_c}", f"rut_empresa_input_{_c}",
        f"direccion_input_{_c}",
        f"cliente_comuna_{_c}", f"cliente_region_{_c}",
        f"proyecto_direccion_{_c}",
        f"proyecto_comuna_{_c}", f"proyecto_region_{_c}",
        f"ej_nombre_fixed_{_c}", f"ej_correo_fixed_{_c}", f"ej_tel_fixed_{_c}",
        f"asesor_select_{_c}", f"asesor_correo_input_{_c}", f"asesor_telefono_input_{_c}",
        f"fecha_inicio_{_c}", f"fecha_termino_{_c}", f"observaciones_input_{_c}",
    ]:
        if _k in st.session_state:
            del st.session_state[_k]
    if '_pres_cat' in st.query_params:
        del st.query_params['_pres_cat']


def _construir_datos_guardar_simple():
    ft = formatear_telefono(st.session_state.get('telefono_raw', '') or '')
    dc = {
        'Nombre': st.session_state.get('nombre_input', ''),
        'RUT': st.session_state.get('rut_display', ''),
        'Correo': st.session_state.get('correo_input', ''),
        'Teléfono': ft,
        'Dirección': st.session_state.get('direccion_input', ''),
        'ComunaCliente': st.session_state.get('cliente_comuna', ''),
        'RegionCliente': st.session_state.get('cliente_region', ''),
        'DireccionProyecto': st.session_state.get('proyecto_direccion', ''),
        'ComunaProyecto': st.session_state.get('proyecto_comuna', ''),
        'RegionProyecto': st.session_state.get('proyecto_region', ''),
        'TipoCliente': st.session_state.get('cliente_tipo', 'natural'),
        'EmpresaCliente': st.session_state.get('cliente_empresa', ''),
        'RutEmpresa': st.session_state.get('cliente_rut_empresa', ''),
        'Observaciones': st.session_state.get('observaciones_input', ''),
    }
    nom = st.session_state.get('asesor_seleccionado', '')
    if nom == 'Seleccionar asesor': nom = ''
    da = {
        'Nombre Ejecutivo': nom,
        'Correo Ejecutivo': st.session_state.get('correo_asesor', ''),
        'Teléfono Ejecutivo': st.session_state.get('telefono_asesor', ''),
    }
    fi = st.session_state.get('fecha_inicio', datetime.now().date())
    ft2 = st.session_state.get('fecha_termino', (datetime.now() + timedelta(days=15)).date())
    proy = {
        'fecha_inicio': str(fi), 'fecha_termino': str(ft2),
        'dias_validez': (ft2 - fi).days,
        'observaciones': st.session_state.get('observaciones_input', ''),
    }
    cfg = {'margen': st.session_state.get('margen', 0), 'modo_admin': st.session_state.get('modo_admin', False)}
    carrito = st.session_state.get('carrito', [])
    if carrito:
        df_c = pd.DataFrame(carrito); sb = df_c['Subtotal'].sum()
        mg = st.session_state.get('margen', 0)
        sc = sum(i['Cantidad'] * aplicar_margen_item(i['Precio Unitario'], mg, i.get('Categoria')) for i in carrito) if (st.session_state.get('modo_admin') or (mg > 0 and st.session_state.get('es_supervisor'))) else sb
        iva = sc * 0.19; tot = sc + iva
    else:
        sb = sc = iva = tot = 0
    tots = {'subtotal_sin_margen': sb, 'subtotal_con_margen': sc, 'iva': iva, 'total': tot}
    pn = st.session_state.get('plano_nombre') if st.session_state.get('plano_adjunto') else None
    pd2 = st.session_state.get('plano_adjunto') if st.session_state.get('plano_adjunto') else None
    return dc, da, proy, cfg, tots, pn, pd2


def render_floating_panels():
    """FAB Guardar, Margen popover y Checklist — se renderizan fuera de cualquier tab.
    Los elementos usan position:fixed individualmente, por lo que quedan fuera del flujo normal
    sin necesidad de colapsar sus contenedores padre."""
    _es_solo_lectura_fab = st.session_state.get('_adj_es_adj', False) and not st.session_state.get('es_root', False)
    _hash_actual = calcular_hash_estado()
    _hay_cambios = _hash_actual != st.session_state.get('hash_ultimo_guardado')
    _mostrar_fab = (
        len(st.session_state.get('carrito', [])) > 0
        and not _es_solo_lectura_fab
        and not st.session_state.get('recien_guardado', False)
        and not st.session_state.get('recien_cargado', False)
        and _hay_cambios
    )
    # Estado de cambios real (mismo criterio que el FAB, sin excluir solo-lectura):
    # lo reutiliza el botón "Cerrar" para no preguntar cuando NO hay cambios.
    st.session_state['_editor_dirty'] = (
        len(st.session_state.get('carrito', [])) > 0
        and not st.session_state.get('recien_guardado', False)
        and not st.session_state.get('recien_cargado', False)
        and _hay_cambios
    )
    if st.session_state.get('recien_guardado', False):
        st.session_state.recien_guardado = False
    if st.session_state.get('recien_cargado', False):
        st.session_state.recien_cargado = False

    # NOTA: render_floating_panels() se invoca en app.py DESPUÉS del render de
    # la página (no antes). Así los wrappers de estos paneles (FAB, margen,
    # progreso) quedan DESPUÉS del page-hdr en el flujo flex y su `gap` no
    # empuja el header hacia abajo. Los paneles usan position:fixed, así que
    # su posición visual no depende de dónde estén en el DOM.

    # ── FAB GUARDAR FLOTANTE ────────────────────────────────────────────────
    if _mostrar_fab:
        st.markdown("""
<style>
@keyframes pfab{
    0%{box-shadow:0 8px 24px rgba(91,124,250,0.5);}
    50%{box-shadow:0 8px 40px rgba(91,124,250,0.9),0 0 0 12px rgba(91,124,250,0.15);}
    100%{box-shadow:0 8px 24px rgba(91,124,250,0.5);}
}
.st-key-btn_fab_guardar {
    position: fixed !important; bottom: 1.5rem !important;
    z-index: 999999 !important;
    /* El `left` lo define sidebar_nav con el `ancho` estático del sidebar
       (correcto en cada render) + transición. Aquí NO seteamos left para
       no competir con esa regla. */
}
.st-key-btn_fab_guardar button {
    background: linear-gradient(135deg,#5b7cfa,#8b5cf6) !important;
    color: #fff !important; border: none !important;
    border-radius: 50px !important; padding: 0.85rem 1.6rem !important;
    font-size: 0.95rem !important; font-weight: 700 !important;
    animation: pfab 2s infinite !important; white-space: nowrap !important;
    min-width: 140px !important;
    display: inline-flex !important; align-items: center !important;
    justify-content: center !important; gap: 8px !important;
}
/* Ícono SVG (save) en lugar del emoticon 💾 */
.st-key-btn_fab_guardar button::before {
    content: "" !important; flex-shrink: 0 !important;
    width: 18px !important; height: 18px !important;
    background: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='18' height='18' viewBox='0 0 24 24' fill='none' stroke='white' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z'/%3E%3Cpolyline points='17 21 17 13 7 13 7 21'/%3E%3Cpolyline points='7 3 7 8 15 8'/%3E%3C/svg%3E") no-repeat center/contain !important;
}
.st-key-btn_fab_guardar button:hover {
    transform: translateY(-3px) !important; animation: none !important;
}
</style>""", unsafe_allow_html=True)
        if st.button("Guardar", key="btn_fab_guardar"):
            try:
                dc_g, da_g, proy_g, cfg_g, tots_g, pn_g, pd_g = _construir_datos_guardar_simple()
                num_g = st.session_state.cotizacion_cargada or generar_numero_unico()
                _usr_log = st.session_state.get('auth_nombre', '') or st.session_state.get('auth_email', '')
                guardar_cotizacion(num_g, dc_g, da_g, proy_g,
                                   st.session_state.carrito, cfg_g, tots_g, pn_g, pd_g,
                                   usuario_logueado=_usr_log)
                st.session_state.cotizacion_cargada = num_g
                # Refrescar el estado del badge del header tras guardar (preserva
                # estados terminales que no dependen del editor).
                _prev_est = st.session_state.get('cotizacion_cargada_estado', '')
                if _prev_est not in ('PROYECTO TERMINADO', 'ADJUDICADO', 'RECHAZADO'):
                    _as_sel = st.session_state.get('asesor_seleccionado', '')
                    st.session_state['cotizacion_cargada_estado'] = calcular_estado_label(
                        st.session_state.get('nombre_input', ''), st.session_state.get('correo_input', ''),
                        _as_sel if _as_sel != 'Seleccionar asesor' else '', '', '',
                        st.session_state.get('margen', 0) or 0,
                        bool(st.session_state.get('plano_adjunto') or st.session_state.get('pdf_url') or st.session_state.get('plano_nombre')))
                st.session_state.hash_ultimo_guardado = calcular_hash_estado()
                st.session_state.recien_guardado = True
                st.session_state.counter += 1
                try:
                    _tiene_plano = bool(st.session_state.get('plano_adjunto') or st.session_state.get('pdf_url') or st.session_state.get('plano_nombre'))
                    _margen_notif = float(st.session_state.get('margen', 0) or 0)
                    _cli_nombre = st.session_state.get('nombre_input', '') or ''
                    _ej_email = st.session_state.get('auth_email', '') or ''
                    _ej_nombre = st.session_state.get('auth_nombre', '') or _ej_email
                    _monto = tots_g.get('total', 0) if isinstance(tots_g, dict) else 0
                    if _tiene_plano:
                        import threading as _thr
                        from utils.notificaciones import notificar_cotizacion_autorizada, notificar_nueva_cotizacion
                        if _margen_notif > 0:
                            _sup_nombre = st.session_state.get('auth_nombre', '') or st.session_state.get('auth_email', '')
                            _thr.Thread(target=notificar_cotizacion_autorizada,
                                        args=(num_g, _cli_nombre, _margen_notif, _ej_email, _ej_nombre, _sup_nombre, _monto),
                                        daemon=True).start()
                        else:
                            _thr.Thread(target=notificar_nueva_cotizacion,
                                        args=(num_g, _ej_nombre, _cli_nombre, _monto, 'Borrador con plano', _ej_email),
                                        daemon=True).start()
                except Exception:
                    pass
                st.rerun()
            except Exception as _eg:
                st.error(f"Error al guardar: {_eg}")

    # ── MARGEN FAB (solo admin/root) ──────────────────────────────────────
    _margen_actual = st.session_state.margen
    _mstr = f"{_margen_actual:.3f}"
    # Aparece en TODAS las pestañas mientras haya una cotización en curso:
    # creándose (carrito con items) o cargada desde COTIZACIONES. Sin eso
    # (carrito vacío y nada cargado, p.ej. al cerrar el presupuesto) NO se muestra.
    _hay_cotizacion = bool(
        st.session_state.get('cotizacion_cargada') or
        len(st.session_state.get('carrito', [])) > 0
    )
    if st.session_state.modo_admin and not _es_solo_lectura_fab and _hay_cotizacion:
        _color_fab = '#10b981' if _margen_actual > 0 else '#6b7280'
        _pct_bar = min(int(_margen_actual), 100)
        # El popover se ancla a la derecha del sidebar. El estado del sidebar es
        # 100% CSS (clase html.ec-sbc): por defecto expandido (256px) y el
        # colapsado (76px) se aplica vía esa clase (ver overrides abajo), así
        # sigue al sidebar al colapsar/expandir SIN rerun.
        _sb_w = "256px"
        _sb_ease = "0.32s cubic-bezier(0.22,1,0.36,1)"
        st.markdown(f"""
<style>
section[data-testid="stMain"] div[data-testid="stPopover"] {{
    position: fixed !important; left: {_sb_w} !important; top: 50% !important;
    transform: translateY(-50%) !important; bottom: unset !important;
    z-index: 1000000 !important; width: 160px !important;
    transition: left {_sb_ease} !important;
}}
section[data-testid="stMain"] div[data-testid="stPopover"] > div > button {{
    background: white !important; color: {_color_fab} !important;
    border: 1px solid #e2e8f0 !important; border-left: none !important;
    border-radius: 0 10px 10px 0 !important; padding: 14px 8px !important;
    width: 54px !important; min-height: unset !important; height: auto !important;
    display: flex !important; flex-direction: column !important;
    align-items: center !important; justify-content: center !important;
    gap: 2px !important; box-shadow: 0 4px 20px rgba(0,0,0,0.15) !important; font-size: 0 !important;
}}
section[data-testid="stMain"] div[data-testid="stPopover"] > div > button::before {{
    content: "{_mstr}%" !important; font-size: 0.72rem !important;
    font-weight: 900 !important; color: {_color_fab} !important; display: block !important;
}}
section[data-testid="stMain"] div[data-testid="stPopover"] > div > button::after {{
    content: "VER" !important; font-size: 0.5rem !important;
    font-weight: 700 !important; color: #9ca3af !important;
    display: block !important; white-space: pre !important;
}}
/* El cuerpo del popover se PORTALEA fuera de stMain (baseweb lo envuelve en
   div[data-baseweb="popover"] con un transform inline para posicionarlo). Ese
   transform crea un containing-block, por lo que el position:fixed del cuerpo se
   resolvía RELATIVO al wrapper y el panel caía "abajo" pegado al botón en vez de
   centrarse en el viewport. Fijamos el WRAPPER (anulando su transform) y dejamos
   el cuerpo en flujo normal dentro de él → queda a la IZQUIERDA y centrado
   verticalmente, igual que el panel de progreso de la derecha. */
div[data-baseweb="popover"]:has(.ec-mg-marker) {{
    position: fixed !important;
    left: {_sb_w} !important;
    top: 50% !important; transform: translateY(-50%) !important;
    bottom: unset !important; right: unset !important;
    z-index: 1000000 !important;
    transition: left {_sb_ease} !important;
}}
[data-testid="stPopoverBody"]:has(.ec-mg-marker) {{
    position: static !important;
    background: white !important; border-radius: 0 14px 14px 0 !important;
    border: 1px solid #e2e8f0 !important; border-left: none !important;
    box-shadow: 0 8px 28px rgba(0,0,0,0.16) !important;
    padding: 12px 10px !important;
    width: 200px !important; min-width: 200px !important; max-width: 200px !important;
}}
/* ── Panel de margen: diseño (todo acotado a este popover) ── */
/* Quita el gris del contenedor interno de baseweb (theme secondaryBackground). */
[data-testid="stPopoverBody"]:has(.ec-mg-marker) > div {{ background: transparent !important; }}
[data-testid="stPopoverBody"]:has(.ec-mg-marker) [data-testid="stVerticalBlock"] {{ gap: 0.45rem !important; }}
[data-testid="stPopoverBody"]:has(.ec-mg-marker) [data-testid="stMarkdown"] > [data-testid="stMarkdownContainer"] {{ margin-bottom: 0 !important; }}
/* Labels de widgets: mismo estilo que "MARGEN" */
[data-testid="stPopoverBody"]:has(.ec-mg-marker) [data-testid="stWidgetLabel"] p {{ font-size: 0.6rem !important; font-weight: 700 !important; color: #94a3b8 !important;
    text-transform: uppercase !important; letter-spacing: 0.06em !important; line-height: 1.3 !important; }}
[data-testid="stPopoverBody"]:has(.ec-mg-marker) [data-testid="stWidgetLabel"] {{ min-height: 0 !important; margin-bottom: 2px !important; }}
/* Selector % | $ Objetivo: ancho completo, blanco, activo en verde */
[data-testid="stPopoverBody"]:has(.ec-mg-marker) .st-key-mg_modo, [data-testid="stPopoverBody"]:has(.ec-mg-marker) .st-key-mg_modo > div, [data-testid="stPopoverBody"]:has(.ec-mg-marker) .st-key-mg_modo [data-testid="stButtonGroup"] {{ width: 100% !important; }}
[data-testid="stPopoverBody"]:has(.ec-mg-marker) .st-key-mg_modo div:has(> button) {{ display: flex !important; flex-wrap: nowrap !important; width: 100% !important; max-width: none !important; gap: 0 !important; }}
[data-testid="stPopoverBody"]:has(.ec-mg-marker) .st-key-mg_modo button {{ flex: 1 1 50% !important; min-width: 0 !important; min-height: 30px !important; padding: 3px 6px !important;
    background: #ffffff !important; color: #64748b !important; border: 1px solid #e2e8f0 !important;
    font-weight: 600 !important; box-shadow: none !important; }}
[data-testid="stPopoverBody"]:has(.ec-mg-marker) .st-key-mg_modo button p {{ font-size: 0.74rem !important; }}
[data-testid="stPopoverBody"]:has(.ec-mg-marker) .st-key-mg_modo button:hover {{ background: #f8fafc !important; color: #0f172a !important; }}
[data-testid="stPopoverBody"]:has(.ec-mg-marker) .st-key-mg_modo button[data-testid="stBaseButton-segmented_controlActive"] {{
    background: #ecfdf5 !important; color: #047857 !important; border-color: #10b981 !important; position: relative; z-index: 1; }}
/* Inputs: blancos con borde suave */
[data-testid="stPopoverBody"]:has(.ec-mg-marker) [data-baseweb="input"], [data-testid="stPopoverBody"]:has(.ec-mg-marker) [data-baseweb="base-input"] {{ background: #ffffff !important; }}
[data-testid="stPopoverBody"]:has(.ec-mg-marker) [data-testid="stTextInput"] [data-baseweb="input"], [data-testid="stPopoverBody"]:has(.ec-mg-marker) [data-testid="stNumberInput"] [data-baseweb="input"] {{
    border: 1px solid #e2e8f0 !important; border-radius: 10px !important; }}
[data-testid="stPopoverBody"]:has(.ec-mg-marker) input {{ font-weight: 700 !important; color: #0f172a !important; background: #ffffff !important; }}
[data-testid="stPopoverBody"]:has(.ec-mg-marker) input::placeholder {{ font-weight: 400 !important; color: #cbd5e1 !important; }}
[data-testid="stPopoverBody"]:has(.ec-mg-marker) [data-testid="stNumberInputStepDown"], [data-testid="stPopoverBody"]:has(.ec-mg-marker) [data-testid="stNumberInputStepUp"] {{ background: #ffffff !important; color: #64748b !important; }}
/* Atajos de redondeo: chips compactos */
[data-testid="stPopoverBody"]:has(.ec-mg-marker) [class*="st-key-mg_obj_sc_"] button {{ min-height: 30px !important; padding: 2px 8px !important; border-radius: 9px !important;
    background: #ffffff !important; border: 1px solid #e2e8f0 !important; color: #334155 !important; box-shadow: none !important; }}
[data-testid="stPopoverBody"]:has(.ec-mg-marker) [class*="st-key-mg_obj_sc_"] button p {{ font-size: 0.78rem !important; font-weight: 600 !important; }}
[data-testid="stPopoverBody"]:has(.ec-mg-marker) [class*="st-key-mg_obj_sc_"] button:hover {{ border-color: #10b981 !important; color: #047857 !important; background: #f0fdf4 !important; }}
/* Botón Aplicar: verde sólido */
[data-testid="stPopoverBody"]:has(.ec-mg-marker) .st-key-btn_aplicar_margen button, [data-testid="stPopoverBody"]:has(.ec-mg-marker) .st-key-btn_aplicar_margen_obj button {{
    background: #10b981 !important; border: 1px solid #10b981 !important; color: #ffffff !important; border-radius: 10px !important;
    min-height: 34px !important; box-shadow: 0 4px 12px rgba(16,185,129,0.25) !important; }}
[data-testid="stPopoverBody"]:has(.ec-mg-marker) .st-key-btn_aplicar_margen button p, [data-testid="stPopoverBody"]:has(.ec-mg-marker) .st-key-btn_aplicar_margen_obj button p {{ color: #ffffff !important; font-weight: 700 !important; font-size: 0.8rem !important; }}
[data-testid="stPopoverBody"]:has(.ec-mg-marker) .st-key-btn_aplicar_margen button:hover, [data-testid="stPopoverBody"]:has(.ec-mg-marker) .st-key-btn_aplicar_margen_obj button:hover {{ background: #059669 !important; border-color: #059669 !important; }}
/* Bloques informativos del modo "$ Objetivo" */
.ec-mg-obj-act {{ font-size: 0.62rem; color: #94a3b8; text-transform: uppercase; letter-spacing: 0.06em; font-weight: 700; text-align: center; line-height: 1.35; }}
.ec-mg-obj-act b {{ display: block; font-size: 0.95rem; color: #0f172a; letter-spacing: 0; text-transform: none; font-weight: 800; }}
.ec-mg-obj-range {{ border: 1px dashed #cbd5e1; border-radius: 10px; padding: 5px 8px; }}
.ec-mg-obj-range div {{ display: flex; justify-content: space-between; align-items: baseline; gap: 6px; font-size: 0.62rem; color: #64748b; }}
.ec-mg-obj-range b {{ font-size: 0.74rem; color: #0f172a; white-space: nowrap; }}
.ec-mg-obj-lbl {{ font-size: 0.6rem; font-weight: 700; color: #94a3b8; text-transform: uppercase; letter-spacing: 0.06em; margin: 2px 0 -2px; }}
.ec-mg-obj-res {{ background: #ecfdf5; border: 1px solid #a7f3d0; border-radius: 10px; padding: 7px 9px; }}
.ec-mg-obj-res div {{ display: flex; justify-content: space-between; align-items: baseline; gap: 6px; font-size: 0.64rem; color: #065f46; }}
.ec-mg-obj-res b {{ font-size: 0.86rem; color: #047857; white-space: nowrap; }}
.ec-mg-obj-warn {{ background: #fef2f2; border: 1px solid #fecaca; color: #b91c1c; border-radius: 10px; padding: 7px 9px; font-size: 0.68rem; line-height: 1.35; }}
.ec-mg-obj-warn b {{ white-space: nowrap; }}
/* Sidebar colapsado (clase en <html>): el botón-tab Y el panel abierto siguen
   al ancho 76px, quedando pegados al sidebar en ambos estados. */
html.ec-sbc section[data-testid="stMain"] div[data-testid="stPopover"] {{ left: 76px !important; }}
html.ec-sbc div[data-baseweb="popover"]:has(.ec-mg-marker) {{ left: 76px !important; }}
</style>""", unsafe_allow_html=True)
        with st.popover("", use_container_width=False):
            st.markdown(f"""
            <div class="ec-mg-marker"></div>
            <div style="text-align:center;margin-bottom:6px;">
              <div style="font-size:1.4rem;font-weight:900;color:{_color_fab};line-height:1;">{_mstr}%</div>
              <div style="font-size:0.6rem;color:#9ca3af;text-transform:uppercase;letter-spacing:0.05em;">Margen</div>
            </div>
            <div style="background:#f1f5f9;border-radius:99px;height:5px;margin-bottom:10px;overflow:hidden;">
              <div style="width:{_pct_bar}%;height:100%;border-radius:99px;background:{_color_fab};"></div>
            </div>""", unsafe_allow_html=True)
            _panel_margen_fab()
        # (El popover de margen se posiciona con `ancho` estático del sidebar,
        # ya no necesita JS de sincronización de --sb-w.)

    # ── PANEL PROGRESO FLOTANTE (derecha) ───────────────────────────────────
    _mostrar_prog = bool(
        st.session_state.get('cotizacion_cargada') or
        len(st.session_state.get('carrito', [])) > 0
    )
    if _mostrar_prog:
        _ss = st.session_state
        _es_juridica = _ss.get('cliente_tipo', 'natural') == 'juridica'
        _asesor_ok = bool(_ss.get('asesor_seleccionado', '') and _ss.get('asesor_seleccionado') != 'Seleccionar asesor')
        _campos_prog = [
            ('Presupuesto',     25, bool(len(_ss.get('carrito', [])) > 0)),
            ('Plano PDF',       10, bool(_ss.get('plano_adjunto') or _ss.get('pdf_url') or _ss.get('plano_nombre'))),
            ('Datos asesor',    10, _asesor_ok),
            ('Nombre cliente',  10, bool(str(_ss.get('nombre_input', '')).strip())),
            ('Correo',           8, bool(str(_ss.get('correo_input', '')).strip())),
            ('RUT',              8, bool(str(_ss.get('rut_display', '')).strip())),
            ('Teléfono',    5, bool(str(_ss.get('telefono_raw', '')).strip())),
            ('Descripción', 5, bool(str(_ss.get('observaciones_input', '')).strip())),
            ('Dir. cliente',     5, bool(str(_ss.get('direccion_input', '')).strip())),
            ('Dir. proyecto',    5, bool(str(_ss.get('proyecto_direccion', '')).strip())),
        ]
        if _es_juridica:
            _campos_prog.append(('Empresa', 5, bool(str(_ss.get('cliente_empresa', '')).strip())))
            _campos_prog.append(('RUT empresa', 4, bool(str(_ss.get('cliente_rut_empresa', '')).strip())))
        _total_peso_p = sum(p for _, p, _ in _campos_prog)
        _peso_ok_p = sum(p for _, p, v in _campos_prog if v)
        _pct_p = int(round(_peso_ok_p / _total_peso_p * 100)) if _total_peso_p > 0 else 0
        if _pct_p == 100:   _pc_p = '#10b981'
        elif _pct_p >= 70:  _pc_p = '#f97316'
        elif _pct_p >= 40:  _pc_p = '#eab308'
        else:               _pc_p = '#ef4444'
        _items_parts_p = []
        for _lbl_p, _, _ok_p in _campos_prog:
            _ic_p = '&#9989;' if _ok_p else '&#11036;'
            _col_p = '#374151' if _ok_p else '#9ca3af'
            _fw_p = '600' if _ok_p else '400'
            _items_parts_p.append(
                f'<div style="display:flex;align-items:center;gap:6px;padding:2px 0;">'
                f'<span style="font-size:0.7rem;">{_ic_p}</span>'
                f'<span style="font-size:0.7rem;color:{_col_p};font-weight:{_fw_p};">{_lbl_p}</span>'
                f'</div>'
            )
        _items_html_p = ''.join(_items_parts_p)
        _prog_html = (
            # Estado expandido/colapsado persistido en la clase html.ec-prog-collapsed
            # (la gestiona el JS + localStorage). El CSS muestra panel o mini según
            # esa clase, así NO se resetea a expandido en cada rerun/navegación.
            '<style>#_prog_mini{display:none;}'
            'html.ec-prog-collapsed #_prog_panel{display:none!important;}'
            'html.ec-prog-collapsed #_prog_mini{display:block!important;}</style>'
            f'<div id="_prog_panel" style="position:fixed;right:0;top:50%;transform:translateY(-50%);'
            f'z-index:1000000;background:#ffffff;border-radius:14px 0 0 14px;padding:12px 10px;width:148px;'
            f'box-shadow:0 4px 24px rgba(0,0,0,0.12),0 1px 4px rgba(0,0,0,0.06);border:1px solid #e2e8f0;">'
            f'<div style="text-align:center;margin-bottom:8px;">'
            f'<div style="font-size:1.4rem;font-weight:900;color:{_pc_p};line-height:1;">{_pct_p}%</div>'
            f'<div style="font-size:0.62rem;color:#9ca3af;margin-top:1px;text-transform:uppercase;letter-spacing:0.05em;">Completado</div>'
            f'</div>'
            f'<div style="background:#f1f5f9;border-radius:99px;height:6px;margin-bottom:10px;overflow:hidden;">'
            f'<div style="width:{_pct_p}%;height:100%;border-radius:99px;background:{_pc_p};transition:width 0.4s ease;"></div>'
            f'</div>'
            f'<div style="display:flex;flex-direction:column;gap:1px;">{_items_html_p}</div>'
            f'<div id="_prog_toggle" data-action="prog-toggle" style="margin-top:16px;text-align:center;'
            f'cursor:pointer;font-size:0.65rem;color:#9ca3af;padding:3px 0;'
            f'border-top:1px solid #f1f5f9;user-select:none;" title="Ocultar">› Ocultar</div>'
            f'</div>'
            f'<div id="_prog_mini" style="position:fixed;right:0;top:50%;'
            f'transform:translateY(-50%);z-index:1000000;background:{_pc_p};'
            f'border-radius:10px 0 0 10px;padding:14px 8px;cursor:pointer;'
            f'box-shadow:0 4px 20px rgba(0,0,0,0.2);text-align:center;width:54px;" data-action="prog-show">'
            f'<div style="font-size:1.15rem;font-weight:900;color:#fff;line-height:1;">{_pct_p}%</div>'
            f'<div style="margin-top:5px;display:flex;justify-content:center;">{_ic_cot("chart", "rgba(255,255,255,0.9)", 15)}</div>'
            f'<div style="font-size:0.58rem;font-weight:700;color:rgba(255,255,255,0.75);margin-top:3px;letter-spacing:0.06em;">VER</div>'
            f'</div>'
        )
        st.markdown(_prog_html, unsafe_allow_html=True)
        components.html("""<script>
(function(){
    var D=window.parent.document, Wp=window.parent, R=D.documentElement;
    // Aplica el estado guardado (la clase la lee el CSS). Se re-aplica con un
    // par de timeouts porque el HTML del panel se re-pinta en cada rerun.
    function applyProg(){
        if(Wp.localStorage.getItem('ec_prog_collapsed')==='1') R.classList.add('ec-prog-collapsed');
        else R.classList.remove('ec-prog-collapsed');
    }
    applyProg();
    setTimeout(applyProg,50); setTimeout(applyProg,300);
    // El handler se RE-BINDEA en cada rerun: removemos el anterior y agregamos
    // uno fresco del iframe ACTUAL. Antes se bindeaba una sola vez (guard
    // _ecProgBound) desde un iframe de components.html; al navegar/rerun ese
    // iframe se destruye y su handler quedaba MUERTO → el click dejaba de
    // expandir/ocultar. Guardamos la referencia en window.parent para poder
    // removerla aunque el iframe que la creó ya no exista.
    try{ if(Wp._ecProgHandler) D.removeEventListener('click', Wp._ecProgHandler); }catch(_e){}
    Wp._ecProgHandler=function(e){
        // SOLO cambia clase + localStorage (no se resetea solo: el usuario
        // decide expandir u ocultar y se mantiene al navegar).
        var el=e.target&&e.target.closest?e.target.closest('[data-action]'):null;
        if(!el)return;
        var a=el.getAttribute('data-action');
        if(a==='prog-toggle'){ try{Wp.localStorage.setItem('ec_prog_collapsed','1');}catch(_e){} R.classList.add('ec-prog-collapsed'); }
        else if(a==='prog-show'){ try{Wp.localStorage.setItem('ec_prog_collapsed','0');}catch(_e){} R.classList.remove('ec-prog-collapsed'); }
    };
    D.addEventListener('click', Wp._ecProgHandler);
})();
</script>""", height=1)


def ejecutar_carga_cotizacion():
    """Consume el trigger seteado por 'Cargar presupuesto' (tab COTIZACIONES) y
    vuelca la cotización guardada en el estado del editor (carrito, cliente,
    asesor, proyecto, margen, plano). Debe correr ANTES de instanciar los widgets
    del editor. Devuelve True si cargó algo."""
    if not (st.session_state.get('cargar_cotizacion_trigger') and st.session_state.get('cotizacion_a_cargar')):
        return False
    cotizacion = st.session_state.cotizacion_a_cargar
    st.session_state.carrito = cotizacion.get('productos', []) or []
    st.session_state.modelo_base = cotizacion.get('modelo_predefinido') or None
    st.session_state.nombre_input = cotizacion.get('cliente_nombre', '')
    rut_valor = cotizacion.get('cliente_rut', '') or ''
    st.session_state.rut_display = rut_valor
    st.session_state.rut_raw = re.sub(r'[^0-9kK]', '', rut_valor)
    if st.session_state.rut_raw and len(st.session_state.rut_raw) >= 2:
        valido, mensaje = validar_rut(st.session_state.rut_raw)
        st.session_state.rut_valido = valido
        st.session_state.rut_mensaje = mensaje
    else:
        st.session_state.rut_valido = False
        st.session_state.rut_mensaje = "RUT incompleto"
    st.session_state.correo_input = cotizacion.get('cliente_email', '')
    _tel_cot = cotizacion.get('cliente_telefono', '') or ''
    _dig_cot, _val_cot, _msg_cot = _validar_telefono_cliente(_tel_cot)
    st.session_state.telefono_raw     = _dig_cot if _dig_cot else _tel_cot
    st.session_state.telefono_valido  = _val_cot
    st.session_state.telefono_mensaje = _msg_cot
    st.session_state.direccion_input    = cotizacion.get('cliente_direccion', '')
    st.session_state.cliente_comuna      = cotizacion.get('cliente_comuna', '')
    st.session_state.cliente_region      = cotizacion.get('cliente_region', '')
    st.session_state.proyecto_direccion  = cotizacion.get('proyecto_direccion', '')
    st.session_state.proyecto_comuna     = cotizacion.get('proyecto_comuna', '')
    st.session_state.proyecto_region     = cotizacion.get('proyecto_region', '')
    st.session_state.cliente_tipo         = cotizacion.get('cliente_tipo', 'natural')
    st.session_state.cliente_empresa      = cotizacion.get('cliente_empresa', '')
    st.session_state.cliente_rut_empresa  = cotizacion.get('cliente_rut_empresa', '')
    _rut_emp_raw = re.sub(r'[^0-9kK]', '', cotizacion.get('cliente_rut_empresa', '') or '')
    st.session_state.rut_empresa_raw     = _rut_emp_raw
    st.session_state.rut_empresa_display = formatear_rut(_rut_emp_raw) if _rut_emp_raw else ''
    nombre_asesor = cotizacion.get('asesor_nombre', '')
    st.session_state.asesor_seleccionado = nombre_asesor if nombre_asesor else "Seleccionar asesor"
    st.session_state.correo_asesor = cotizacion.get('asesor_email', '')
    st.session_state.telefono_asesor = cotizacion.get('asesor_telefono', '')
    if cotizacion.get('proyecto_fecha_inicio'):
        try:
            st.session_state.fecha_inicio = datetime.strptime(cotizacion['proyecto_fecha_inicio'], '%Y-%m-%d').date()
        except Exception:
            st.session_state.fecha_inicio = datetime.now().date()
    else:
        st.session_state.fecha_inicio = datetime.now().date()
    if cotizacion.get('proyecto_fecha_termino'):
        try:
            st.session_state.fecha_termino = datetime.strptime(cotizacion['proyecto_fecha_termino'], '%Y-%m-%d').date()
        except Exception:
            st.session_state.fecha_termino = (datetime.now() + timedelta(days=15)).date()
    else:
        st.session_state.fecha_termino = (datetime.now() + timedelta(days=15)).date()
    st.session_state.observaciones_input = cotizacion.get('proyecto_observaciones', '')
    # Supervisor (root/admin): conserva SU propio modo_admin (no lo pisa el
    # presupuesto). NO-supervisor (ejecutivo/operación): NUNCA modo admin, aunque
    # el presupuesto se haya guardado en modo admin — el botón de margen y las
    # cards de comisiones/utilidad son exclusivas de root/admin. (Antes heredaba
    # config_modo_admin del presupuesto → bug grave: al cargar mostraba el margen.)
    if not st.session_state.get('es_supervisor'):
        st.session_state.modo_admin = False
    margen_valor = cotizacion.get('config_margen')
    try:
        st.session_state.margen = float(margen_valor) if margen_valor is not None else 0.0
    except (ValueError, TypeError):
        st.session_state.margen = 0.0
    plano_nombre = cotizacion.get('plano_nombre')
    plano_url = cotizacion.get('plano_url')
    if plano_nombre and plano_url:
        st.session_state.plano_nombre = plano_nombre
        st.session_state.pdf_url = plano_url
        st.session_state.plano_adjunto = None
    else:
        st.session_state.plano_nombre = ""
        st.session_state.plano_adjunto = None
        st.session_state.pdf_url = None
    st.session_state.cotizacion_cargada = cotizacion.get('numero', '')
    # Estado del badge del header: calculado desde los datos GUARDADOS (misma
    # fuente que la tabla) y persistido en una key NO-widget para que sobreviva al
    # cambiar de página — las keys de los widgets del editor (nombre_input, etc.)
    # se limpian al no renderizarse, por eso el header mostraba INCOMPLETO. Así el
    # header SIEMPRE coincide con la tabla.
    st.session_state['cotizacion_cargada_estado'] = calcular_estado_label(
        cotizacion.get('cliente_nombre', ''), cotizacion.get('cliente_email', ''),
        cotizacion.get('asesor_nombre', ''), cotizacion.get('asesor_email', ''),
        cotizacion.get('asesor_telefono', ''), cotizacion.get('config_margen', 0) or 0,
        bool(cotizacion.get('plano_url') or cotizacion.get('plano_nombre')),
        tiene_notariado=bool(cotizacion.get('contrato_notariado_url')),
        tiene_acta=bool(cotizacion.get('acta_url')),
        motivo_rechazo=cotizacion.get('motivo_rechazo', ''))
    st.session_state.counter = st.session_state.get('counter', 0) + 100
    st.session_state.mostrar_visor = False
    st.session_state.pdf_actual = None
    st.session_state.pdf_nombre = ""
    st.session_state.numero_en_visor = None
    st.session_state.cargar_cotizacion_trigger = False
    st.session_state.cotizacion_a_cargar = None
    # Resetear hash y marcar como recién cargado para suprimir el FAB de guardado
    st.session_state.hash_ultimo_guardado = calcular_hash_estado()
    st.session_state.recien_cargado = True
    # Pedir re-fijar el baseline al final del script (tras renderizar TODOS los
    # tabs), cuando los widgets ya normalizaron/recalcularon (carrito, teléfono,
    # etc.). Si no, el hash difiere del crudo y "Cerrar" pregunta en falso.
    st.session_state['_rebaseline_load'] = True
    return True


def render_cerrar_cotizacion_control():
    """Boton oculto + dialogo de cierre de cotizacion. Render a nivel GLOBAL
    (fuera de los tabs) para que el dialogo NO quede ligado al fragment de un
    tab (evita 'Could not find fragment' al accionarlo desde el header)."""
    # Re-fijar baseline tras cargar: aquí (final del script) los widgets de todos
    # los tabs ya normalizaron el estado, así el hash baseline coincide con el
    # estado real y "Cerrar" no detecta cambios falsos.
    if st.session_state.pop('_rebaseline_load', False):
        st.session_state.hash_ultimo_guardado = calcular_hash_estado()
    st.markdown(
        '<style>.st-key-btn_cerrar_cotizacion{visibility:hidden!important;height:0!important;'
        'overflow:hidden!important;margin:0!important;padding:0!important;'
        'min-height:0!important;max-height:0!important;}</style>',
        unsafe_allow_html=True,
    )
    if st.button("🗑️ Cerrar Cotización", key="btn_cerrar_cotizacion"):
        # Usa el MISMO criterio de cambios que el FAB (_editor_dirty), así no
        # pregunta cuando no hay modificaciones reales (recién cargado/guardado).
        if st.session_state.get('_editor_dirty', False):
            _dc2, _da2, _proy2, _cfg2, _tots2, _pn2, _pd2 = _construir_datos_guardar_simple()
            st.session_state.datos_pendientes_cerrar = {
                'datos_c': _dc2, 'datos_a': _da2, 'proy': _proy2, 'cfg': _cfg2,
                'tots': _tots2, 'pnom': _pn2, 'pdat': _pd2,
                'numero': st.session_state.cotizacion_cargada,
            }
            st.session_state.mostrar_advertencia_cerrar = True
            st.rerun()
        else:
            limpiar_todo()
            st.rerun()

    if st.session_state.get('mostrar_advertencia_cerrar', False):
        @st.dialog("⚠️ Cambios sin guardar")
        def _dialogo_advertencia_cerrar():
            _es_adj_c = (st.session_state.get('_adj_es_adj', False) and
                         st.session_state.get('_adj_check_ep') == st.session_state.get('cotizacion_cargada', ''))
            _solo_lect = _es_adj_c and st.session_state.modo_admin and not st.session_state.get('es_root', False)
            if _solo_lect:
                st.info("🔵 Presupuesto ADJUDICADO — Solo lectura. No se puede guardar.")
                _col_desc, _col_canc = st.columns(2)
            else:
                st.warning("Tienes cambios sin guardar. ¿Qué deseas hacer?")
                _col_guar, _col_desc, _col_canc = st.columns(3)
                with _col_guar:
                    if st.button("💾 Guardar y cerrar", use_container_width=True, type="primary", key="dialog_cerrar_guardar"):
                        _dp = st.session_state.datos_pendientes_cerrar
                        _usr = st.session_state.get('auth_nombre', '') or st.session_state.get('auth_email', '')
                        guardar_cotizacion(_dp['numero'], _dp['datos_c'], _dp['datos_a'],
                                           _dp['proy'], st.session_state.carrito,
                                           _dp['cfg'], _dp['tots'], _dp['pnom'], _dp['pdat'],
                                           usuario_logueado=_usr)
                        limpiar_todo()
                        st.session_state.datos_pendientes_cerrar = None
                        st.session_state.mostrar_advertencia_cerrar = False
                        st.rerun()
            with _col_desc:
                if st.button("🗑️ Descartar y cerrar", use_container_width=True, key="dialog_cerrar_descartar"):
                    limpiar_todo()
                    st.session_state.datos_pendientes_cerrar = None
                    st.session_state.mostrar_advertencia_cerrar = False
                    st.rerun()
            with _col_canc:
                if st.button("✖️ Cancelar", use_container_width=True, key="dialog_cerrar_cancelar"):
                    st.session_state.datos_pendientes_cerrar = None
                    st.session_state.mostrar_advertencia_cerrar = False
                    st.rerun()
        _dialogo_advertencia_cerrar()


def render_tab_cotizacion(supabase, supabase_admin, supa_url, supa_key, **deps):
    # Carga diferida: si se pulsó "Cargar presupuesto" en COTIZACIONES, volcamos
    # la cotización al editor ANTES de instanciar los widgets de este tab.
    if ejecutar_carga_cotizacion():
        # El header (render_layout) corre ANTES que esta carga, así que en el
        # primer render mostraría estado viejo; un rerun lo refresca de inmediato.
        st.rerun()
    # Confirmación al llegar desde "Cargar presupuesto" (navegación automática).
    _ep_cargado_toast = st.session_state.pop('_toast_cargado', None)
    if _ep_cargado_toast:
        st.toast(f"Presupuesto {_ep_cargado_toast} cargado", icon="✅")
    st.markdown("""
    <style>
    .hdr1 {
        background: linear-gradient(135deg, #0d2266 0%, #0d47a1 100%);
        border-radius: 20px; padding: 34px 36px; margin-bottom: 28px;
        display: flex; align-items: center; gap: 16px;
        box-shadow: 0 8px 32px rgba(37,99,235,0.25);
        position: relative; overflow: hidden;
    }
    .hdr1::before {
        content: ''; position: absolute; top: -40px; right: -40px;
        width: 180px; height: 180px; border-radius: 50%;
        background: rgba(255,255,255,0.04); pointer-events: none;
    }
    .hdr1::after {
        content: ''; position: absolute; bottom: -60px; right: 80px;
        width: 240px; height: 240px; border-radius: 50%;
        background: rgba(255,255,255,0.03); pointer-events: none;
    }
    .hdr1 h2 { color: #fff !important; margin: 0; font-size: 0.88rem; font-weight: 700;
                 font-family: 'Montserrat', sans-serif; letter-spacing: 0.05em; text-transform: uppercase; }
    .hdr1 p  { color: rgba(255,255,255,0.65) !important; margin: 1px 0 0; font-size: 0.92rem; font-family: 'Montserrat', sans-serif; font-weight: 500; letter-spacing: 0.01em; }
    .metric-card-special {
        border-radius: 18px; padding: 1.5rem;
        box-shadow: 0 8px 28px rgba(0,0,0,0.14);
        transition: all 0.3s cubic-bezier(0.4,0,0.2,1);
        border: 1px solid rgba(255,255,255,0.2);
        height: 100%; display: flex; flex-direction: column;
        position: relative; overflow: hidden;
    }
    .metric-card-special::before {
        content: ''; position: absolute; top: -40px; right: -40px;
        width: 120px; height: 120px; border-radius: 50%;
        background: rgba(255,255,255,0.1);
    }
    .metric-card-special::after {
        content: ''; position: absolute; bottom: -20px; left: -20px;
        width: 80px; height: 80px; border-radius: 50%;
        background: rgba(255,255,255,0.06);
    }
    .metric-card-special:hover { transform: translateY(-5px); box-shadow: 0 20px 50px rgba(0,0,0,0.2); }
    .metric-card-total       { background: linear-gradient(135deg, #ef4444 0%, #dc2626 100%); }
    .metric-card-comisiones  { background: linear-gradient(135deg, #f59e0b 0%, #d97706 100%); }
    .metric-card-utilidad    { background: linear-gradient(135deg, #10b981 0%, #059669 100%); }
    /* Filas de desglose de las cards de Métricas */
    .mc-rows { color: rgba(255,255,255,0.9); font-size: 1.02rem; font-family: 'Montserrat', sans-serif; position: relative; z-index: 1; }
    .mc-row  { display: flex; justify-content: space-between; align-items: baseline; gap: 0.6rem; margin-bottom: 0.4rem; }
    .mc-row:last-child { margin-bottom: 0; }
    .mc-row span:last-child { font-weight: 600; white-space: nowrap; }
    .mc-foot { border-top: 2px solid rgba(255,255,255,0.5); margin-top: 1rem; padding-top: 0.6rem;
               display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 0.25rem 0.5rem; position: relative; z-index: 1; }
    .mc-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 1rem; align-items: stretch; }
    .mc-grid .metric-card-special { height: auto; }
    .mc-foot-lbl { white-space: nowrap; font-size: 1.1rem; font-weight: 900; color: #fff; font-family: 'Montserrat', sans-serif;
                   letter-spacing: 0.04em; display: inline-flex; align-items: center; }
    .mc-foot-val { margin-left: auto; white-space: nowrap; font-size: 2.2rem; font-weight: 900; color: #fff; font-family: 'Montserrat', sans-serif; letter-spacing: -0.02em; }
    .mc-foot-note { font-size: 0.78rem; font-weight: 600; color: rgba(255,255,255,0.85); font-family: 'Montserrat', sans-serif; text-align: right; }
    /* Bloque por vendedor (planta / freelance) */
    .mc-head { padding-bottom: 0.2rem; position: relative; z-index: 1; }
    .mc-vend { background: none; border: none; border-top: 1px solid rgba(255,255,255,0.3); border-radius: 0;
               padding: 0.65rem 0 0; margin-top: 0.65rem; font-family: 'Montserrat', sans-serif; color: #fff; position: relative; z-index: 1; }
    .mc-vend-head { display: flex; align-items: center; gap: 0.55rem; font-size: 1.02rem; font-weight: 700; }
    .mc-vend-ic { width: auto; height: auto; border-radius: 0; background: none;
                  display: inline-flex; align-items: center; justify-content: center; flex-shrink: 0; }
    .mc-vend-ic svg { margin-right: 0 !important; }
    .mc-vend-row { display: flex; justify-content: space-between; align-items: baseline; gap: 0.6rem; font-size: 0.98rem;
                   color: rgba(255,255,255,0.9); margin-top: 0.3rem; }
    .mc-vend-row span:last-child { font-weight: 600; white-space: nowrap; }
    .mc-vend-big { display: flex; justify-content: space-between; align-items: baseline; gap: 0.6rem; margin-top: 0.3rem; }
    .mc-vend-big span:first-child { font-size: 0.85rem; font-weight: 800; letter-spacing: 0.05em; text-transform: uppercase; }
    .mc-vend-big span:last-child  { font-size: 1.55rem; font-weight: 900; letter-spacing: -0.02em; white-space: nowrap; }
    </style>
    """, unsafe_allow_html=True)
    render_page_header(
        "presupuesto",
        "Gesti&#243;n de Presupuesto",
        "Agrega productos, aplica m&#225;rgenes y genera tu cotizaci&#243;n en PDF.",
    )

    _es_adjudicado = st.session_state.get('_adj_es_adj', False)
    if _es_adjudicado and st.session_state.modo_admin and not st.session_state.get('es_root'):
        st.markdown("""
        <div style="background:#dbeafe;border-left:4px solid #2563eb;border-radius:0 10px 10px 0;
                    padding:12px 16px;margin-bottom:16px;display:flex;align-items:center;gap:10px;">
          <span style="font-size:1.3rem;">&#128309;</span>
          <div>
            <div style="font-size:13px;font-weight:700;color:#1d4ed8;">Presupuesto ADJUDICADO &#8212; Solo lectura</div>
            <div style="font-size:11px;color:#1e40af;margin-top:2px;">
              Este presupuesto tiene contrato notariado adjuntado. Solo el rol Root puede modificarlo.</div>
          </div>
        </div>
        """, unsafe_allow_html=True)

    fecha_inicio = st.session_state.fecha_inicio
    fecha_termino = st.session_state.fecha_termino

    components.html("""<script>
(function(){
    var D = window.parent.document;
    var _keys = ['modelo_select','cat_manual','item_manual','cat_eliminar','modelo_origen','cat_agregar'];

    function _applyWidth(focusDiv, fwStr) {
        focusDiv.setAttribute('style', 'width:' + fwStr + ';');
        var ul = focusDiv.querySelector('ul');
        if (!ul) return;
        ul.style.width = fwStr;
        var scrollCont = ul.firstElementChild;
        if (scrollCont) {
            scrollCont.style.width = fwStr;
            var virtualInner = scrollCont.firstElementChild;
            if (virtualInner) virtualInner.style.width = fwStr;
        }
        var items = ul.querySelectorAll('li');
        items.forEach(function(li) {
            li.style.whiteSpace = 'nowrap';
            li.style.overflow = 'visible';
            li.style.width = fwStr;
            var txtDiv = li.querySelector('div div');
            if (txtDiv) {
                txtDiv.style.whiteSpace = 'nowrap';
                txtDiv.style.overflow = 'visible';
                txtDiv.style.textOverflow = 'unset';
            }
        });
    }

    function _expand() {
        var focusDivs = D.querySelectorAll('[data-no-focus-lock="true"]');
        if (!focusDivs.length) return;
        focusDivs.forEach(function(focusDiv) {
            var ul = focusDiv.querySelector('ul');
            if (!ul) return;
            var items = ul.querySelectorAll('li');
            if (!items.length) return;
            var maxW = 0;
            items.forEach(function(li) {
                var txt = (li.textContent || li.innerText || '').trim();
                if (!txt) return;
                var sp = D.createElement('span');
                sp.style.cssText = 'position:fixed;top:-9999px;left:-9999px;white-space:nowrap;font-size:14px;font-family:Plus Jakarta Sans,sans-serif;padding:0 24px;visibility:hidden;pointer-events:none;';
                sp.textContent = txt;
                D.body.appendChild(sp);
                var w = sp.getBoundingClientRect().width;
                D.body.removeChild(sp);
                if (w > maxW) maxW = w;
            });
            if (maxW < 50) return;
            var fw = Math.min(maxW + 380, 1200);
            var fwStr = fw + 'px';
            _applyWidth(focusDiv, fwStr);
            if (focusDiv._echObserver) focusDiv._echObserver.disconnect();
            var _savedFw = fwStr;
            var obs = new MutationObserver(function(mutations) {
                mutations.forEach(function(m) {
                    if (m.type === 'attributes' && m.attributeName === 'style') {
                        var cur = focusDiv.getAttribute('style') || '';
                        if (cur.indexOf(_savedFw) === -1) { _applyWidth(focusDiv, _savedFw); }
                    }
                    if (m.type === 'childList') { _applyWidth(focusDiv, _savedFw); }
                });
            });
            obs.observe(focusDiv, { attributes: true, childList: true, subtree: true });
            focusDiv._echObserver = obs;
            setTimeout(function() {
                var still = D.querySelector('[data-no-focus-lock="true"]');
                if (!still && obs) obs.disconnect();
            }, 5000);
        });
    }

    function _attachListeners() {
        _keys.forEach(function(k) {
            var el = D.querySelector('.st-key-' + k);
            if (!el || el._echBound) return;
            el._echBound = true;
            el.addEventListener('mousedown', function() {
                setTimeout(_expand, 100);
                setTimeout(_expand, 300);
                setTimeout(_expand, 600);
            }, true);
        });
    }

    var _pageObs = new MutationObserver(function() { _attachListeners(); });
    _pageObs.observe(D.body, { childList: true, subtree: true });
    setTimeout(_attachListeners, 900);
    setTimeout(_attachListeners, 2200);
})();
</script>""", height=0)

    es_solo_lectura = bool(
        st.session_state.cotizacion_cargada and
        st.session_state.margen > 0 and
        not st.session_state.modo_admin
    )

    if es_solo_lectura:
        st.warning("&#128274; Esta cotizaci&#243;n tiene m&#225;rgenes aplicados. Modo solo lectura. Solo puedes visualizar y generar PDFs.")

    if not es_solo_lectura:
        hojas_modelo = [h for h in _leer_hojas_disponibles(supabase_admin) if h.lower().startswith("modelo")]
        def _total_modelo(nombre_hoja):
            try:
                items = cargar_modelo(nombre_hoja, supabase_admin)
                subtotal = sum(float(i.get('Subtotal', 0) or 0) for i in items)
                return f"${subtotal:,.0f}".replace(',', '.')
            except:
                return ''
        _mod_labels = {f"{h} — {_total_modelo(h)}": h for h in hojas_modelo}
        col_m1, col_m2, col_m3, col_m4, col_m5 = st.columns([1, 1, 1, 1, 0.7])

        with col_m1:
            with st.container(border=True):
                st.markdown('<div style="font-family:Montserrat,sans-serif;font-weight:700;font-size:0.88rem;letter-spacing:0.05em;text-transform:uppercase;color:#0f172a;margin:0 0 6px 0;-webkit-text-fill-color:#0f172a;">' + _ic_cot("clipboard") + 'Modelo Predefinido</div>', unsafe_allow_html=True)
                try:
                    if hojas_modelo:
                        with st.form("_f_modelo", border=False):
                            _mod_sel_label = st.selectbox("Modelo", list(_mod_labels.keys()), key="modelo_select", label_visibility="collapsed")
                            if st.form_submit_button("Cargar", use_container_width=True):
                                modelo_seleccionado = _mod_labels.get(_mod_sel_label, hojas_modelo[0])
                                st.session_state.carrito = cargar_modelo(modelo_seleccionado, supabase_admin)
                                st.session_state.modelo_base = modelo_seleccionado
                                st.session_state.margen = 0.0
                                st.toast(f"✅ Modelo '{modelo_seleccionado}' cargado correctamente.")
                                st.rerun()
                    else:
                        st.caption("Sin modelos")
                except Exception as _e1:
                    st.caption(f"Error: {_e1}")

        with col_m2:
            with st.container(border=True):
                st.markdown('<div style="font-family:Montserrat,sans-serif;font-weight:700;font-size:0.88rem;letter-spacing:0.05em;text-transform:uppercase;color:#0f172a;margin:0 0 6px 0;-webkit-text-fill-color:#0f172a;">' + _ic_cot("search") + '&#205;tems</div>', unsafe_allow_html=True)
                try:
                    df = _leer_hoja_excel("BD Total", supabase_admin)
                    categorias = df["Categorias"].dropna().unique()
                    categoria_seleccionada = st.selectbox("Categor&#237;a", categorias, key="cat_manual", label_visibility="collapsed")
                    items_filtrados = df[df["Categorias"] == categoria_seleccionada].copy()
                    _item_labels = {
                        f"{row['Item']} — ${row['P. Unitario real']:,.0f}".replace(',', '.'): row['Item']
                        for _, row in items_filtrados.iterrows()
                        if row.get('P. Unitario real', 0)
                    }
                    with st.form("_f_item", border=False):
                        _item_sel_label = st.selectbox("&#205;tem", list(_item_labels.keys()), key="item_manual", label_visibility="collapsed")
                        cantidad = st.number_input("Cantidad", min_value=1, value=1, key="cantidad_manual", label_visibility="collapsed")
                        if st.form_submit_button("Agregar", use_container_width=True):
                            item = _item_labels.get(_item_sel_label, items_filtrados["Item"].iloc[0] if len(items_filtrados) else '')
                            existe = False
                            for producto in st.session_state.carrito:
                                if producto["Item"] == item:
                                    producto["Cantidad"] += cantidad
                                    producto["Subtotal"] = producto["Cantidad"] * producto["Precio Unitario"]
                                    existe = True
                                    break
                            if not existe:
                                precio_unitario_original = items_filtrados[items_filtrados["Item"] == item]["P. Unitario real"].values[0]
                                st.session_state.carrito.append({
                                    "Categoria": categoria_seleccionada, "Item": item,
                                    "Cantidad": cantidad, "Precio Unitario": precio_unitario_original,
                                    "Subtotal": precio_unitario_original * cantidad
                                })
                                st.session_state.carrito.sort(key=lambda x: (x['Categoria'], x['Item']))
                                st.toast(f"✅ {item} agregado exitosamente ({cantidad} un.)")
                                st.rerun()
                            else:
                                st.toast(f"✅ {item} actualizado — {cantidad} un. más agregadas")
                except Exception as _e2:
                    st.caption(f"Error: {_e2}")

        with col_m3:
            with st.container(border=True):
                st.markdown('<div style="font-family:Montserrat,sans-serif;font-weight:700;font-size:0.88rem;letter-spacing:0.05em;text-transform:uppercase;color:#0f172a;margin:0 0 6px 0;-webkit-text-fill-color:#0f172a;">' + _ic_cot("trash") + 'Eliminar Categor&#237;a</div>', unsafe_allow_html=True)
                try:
                    if st.session_state.carrito:
                        carrito_df_temp = pd.DataFrame(st.session_state.carrito)
                        categorias_carrito = carrito_df_temp["Categoria"].unique()
                        def _total_cat(cat):
                            try:
                                t = carrito_df_temp[carrito_df_temp['Categoria'] == cat]['Subtotal'].sum()
                                return f"${t:,.0f}".replace(',', '.')
                            except:
                                return ''
                        _cat_elim_labels = {f"{c} — {_total_cat(c)}": c for c in categorias_carrito}
                        with st.form("_f_elim_cat", border=False):
                            _cat_elim_sel = st.selectbox("Eliminar", ["-- Seleccionar --"] + list(_cat_elim_labels.keys()), key="cat_eliminar", label_visibility="collapsed")
                            if st.form_submit_button("Eliminar", use_container_width=True):
                                categoria_eliminar = _cat_elim_labels.get(_cat_elim_sel, _cat_elim_sel)
                                if categoria_eliminar != "-- Seleccionar --":
                                    st.session_state.carrito = [i for i in st.session_state.carrito if i["Categoria"] != categoria_eliminar]
                                    st.toast(f"🗑️ Categoría '{categoria_eliminar}' eliminada del presupuesto.")
                                    st.rerun()
                    else:
                        st.caption("Sin categor&#237;as")
                except Exception as _e3:
                    st.caption(f"Error: {_e3}")

        with col_m4:
            with st.container(border=True):
                st.markdown('<div style="font-family:Montserrat,sans-serif;font-weight:700;font-size:0.88rem;letter-spacing:0.05em;text-transform:uppercase;color:#0f172a;margin:0 0 6px 0;-webkit-text-fill-color:#0f172a;">' + _ic_cot("plus") + 'Agregar Categor&#237;a</div>', unsafe_allow_html=True)
                try:
                    if hojas_modelo:
                        _mod_ori_label = st.selectbox("Modelo", list(_mod_labels.keys()), key="modelo_origen", label_visibility="collapsed")
                        modelo_origen = _mod_labels.get(_mod_ori_label, hojas_modelo[0])
                        df_temp = _leer_hoja_excel(modelo_origen, supabase_admin)
                        categorias_disponibles = df_temp["Categorias"].dropna().unique()
                        try:
                            _items_modelo = cargar_modelo(modelo_origen, supabase_admin)
                            _df_modelo_agr = pd.DataFrame(_items_modelo)
                            _cat_totales = _df_modelo_agr.groupby('Categoria')['Subtotal'].sum()
                        except:
                            _cat_totales = {}
                        def _total_cat_modelo(cat):
                            try:
                                t = _cat_totales.get(cat, 0) if hasattr(_cat_totales, 'get') else _cat_totales[cat]
                                return f"${t:,.0f}".replace(',', '.') if t > 0 else ''
                            except:
                                return ''
                        _cat_agr_labels = {f"{c} — {_total_cat_modelo(c)}": c for c in categorias_disponibles}
                        with st.form("_f_agr_cat", border=False):
                            _cat_agr_sel = st.selectbox("Categor&#237;a", list(_cat_agr_labels.keys()), key="cat_agregar", label_visibility="collapsed")
                            if st.form_submit_button("Agregar", use_container_width=True):
                                categoria_agregar = _cat_agr_labels.get(_cat_agr_sel, categorias_disponibles[0] if len(categorias_disponibles) else '')
                                nuevos_items = cargar_categoria_desde_modelo(modelo_origen, categoria_agregar, supabase_admin)
                                for _ni in nuevos_items:
                                    _existe = False
                                    for _ci in st.session_state.carrito:
                                        if _ci["Item"] == _ni["Item"]:
                                            _ci["Cantidad"] += _ni["Cantidad"]
                                            _ci["Subtotal"] = _ci["Cantidad"] * _ci["Precio Unitario"]
                                            _existe = True
                                            break
                                    if not _existe:
                                        st.session_state.carrito.append(_ni)
                                st.session_state.carrito.sort(key=lambda x: (x['Categoria'], x['Item']))
                                st.toast(f"✅ Categoría '{categoria_agregar}' mezclada al presupuesto.")
                                st.rerun()
                    else:
                        st.caption("Sin modelos")
                except Exception as _e4:
                    st.caption(f"Error: {_e4}")

        with col_m5:
            with st.container(border=True):
                _plano_placeholder = st.empty()
                st.markdown('''
                <style>
                [data-testid="stFileUploader"] section {
                    border: none !important; padding: 0 !important; background: transparent !important;
                }
                [data-testid="stFileUploadDropzone"] {
                    background: linear-gradient(135deg, #667eea 0%, #764ba2 100%) !important;
                    border: none !important; border-radius: 8px !important;
                    padding: 8px 16px !important; min-height: 0 !important;
                }
                [data-testid="stFileUploadDropzone"]:hover { opacity: 0.85 !important; cursor: pointer !important; }
                [data-testid="stFileUploadDropzone"] span { display: none !important; }
                [data-testid="stFileUploadDropzone"] button { display: none !important; }
                [data-testid="stFileUploadDropzone"] p {
                    color: white !important; font-weight: 600 !important;
                    font-size: 14px !important; margin: 0 !important;
                }
                [data-testid="stFileUploadDropzone"] p::before { content: "&#128206; " !important; }
                div[data-testid="stFileUploader"] > label { display:none !important; }
                [data-testid="stFileUploader"] small { display:none !important; }
                </style>
                ''', unsafe_allow_html=True)
                uploaded_file = st.file_uploader("Subir Plano PDF", type=["pdf"], key=f"plano_uploader_{st.session_state.counter}", label_visibility="collapsed")
                if uploaded_file is not None:
                    if uploaded_file.name != st.session_state.plano_nombre:
                        st.session_state.plano_adjunto = uploaded_file.getvalue()
                        st.session_state.plano_nombre = uploaded_file.name
                        st.session_state['_toast_msg'] = f"&#128206; Plano '{uploaded_file.name}' adjuntado exitosamente."
                    st.success(f"&#9989; {st.session_state.plano_nombre}")
                elif st.session_state.plano_nombre:
                    st.info(f"&#128206; {st.session_state.plano_nombre}")
                    if st.button("&#10060; Quitar plano", key="btn_quitar_plano", use_container_width=True):
                        st.session_state.plano_adjunto = None
                        st.session_state.plano_nombre = ""
                        st.rerun()
                _plano_ok_post = bool(st.session_state.get('plano_adjunto') or st.session_state.get('pdf_url') or st.session_state.get('plano_nombre'))
                _plano_dot_post = '<span class="_hb_dot"><span class="_hb_check_wrap"></span><svg style="position:absolute;inset:0;width:20px;height:20px;" viewBox="0 0 20 20"><polyline points="3,10 7.5,14.5 17,5" fill="none" stroke="white" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg></span>' if _plano_ok_post else '<span class="_hb_dot"><span class="_hb_ring_r"></span><span class="_hb_core_r"></span></span>'
                _plano_mostrar_hb = len(st.session_state.get('carrito', [])) > 0 and not es_solo_lectura
                _plano_placeholder.markdown(f'<div style="font-family:Montserrat,sans-serif;font-weight:700;font-size:0.88rem;letter-spacing:0.05em;text-transform:uppercase;color:#0f172a;margin:0 0 6px 0;-webkit-text-fill-color:#0f172a;"><span class="_hb_wrap">{_ic_cot("paperclip")}Plano PDF{_plano_dot_post if _plano_mostrar_hb else ""}</span></div>', unsafe_allow_html=True)

    else:
        col_m1, col_m2, col_m3, col_m4 = st.columns(4)
        for col, label in zip([col_m1, col_m2, col_m3, col_m4], ["MODELO PREDEFINIDO", "ITEMS", "ELIMINAR CATEGOR&#205;A", "AGREGAR CATEGOR&#205;A"]):
            with col:
                st.markdown(f"**{label}**")
                st.info("Modo lectura")

    # Variables de m&#233;tricas con valores por defecto
    utilidad_real = 0
    total_comisiones = 0
    comision_vendedor = 0
    comision_supervisor = 0
    margen_valor = 0
    subtotal_base = 0
    subtotal_general = 0
    total = 0
    iva = 0

    if st.session_state.carrito:
        st.markdown("---")
        if not st.session_state.modo_admin:
            st.markdown('<div style="font-family:Montserrat,sans-serif;font-weight:700;font-size:0.88rem;letter-spacing:0.05em;text-transform:uppercase;color:#0f172a;margin:0 0 6px 0;-webkit-text-fill-color:#0f172a;text-align:center;display:flex;align-items:center;justify-content:center;">' + _ic_cot("chart") + 'Resumen del Presupuesto</div>', unsafe_allow_html=True)
            if st.session_state.margen > 0:
                st.caption(f"Margen del {_fmt_pct(st.session_state.margen)}% aplicado")
        if st.session_state.modo_admin:
            st.markdown('<div style="font-family:Montserrat,sans-serif;font-weight:700;font-size:0.88rem;letter-spacing:0.05em;text-transform:uppercase;color:#0f172a;margin:0 0 6px 0;-webkit-text-fill-color:#0f172a;text-align:center;display:flex;align-items:center;justify-content:center;">' + _ic_cot("chart") + 'Resumen del Presupuesto</div>', unsafe_allow_html=True)

        # Triggers ocultos para popup HTML en iframe: apply_trg + del_N por ítem
        if not es_solo_lectura and st.session_state.carrito:
            st.markdown('<style>.st-key-_apply_trg,[class*="st-key-_del_"]{display:none!important;}</style>', unsafe_allow_html=True)
            _apply_hit = st.button('a', key='_apply_trg')
            _del_clicked = None
            for _bi_btn in range(len(st.session_state.carrito)):
                if st.button('d', key=f'_del_{_bi_btn}'):
                    _del_clicked = _bi_btn
            if _apply_hit:
                _apply_data = st.query_params.get('_apply_qty', '')
                if _apply_data:
                    _itm_q, _, _qty_s = _apply_data.partition('|||')
                    _itm_q = _itm_q.strip()
                    _qty_n = max(1, int(_qty_s.strip())) if _qty_s.strip().isdigit() else 1
                    for _ci in st.session_state.carrito:
                        if _ci['Item'] == _itm_q:
                            _ci['Cantidad'] = _qty_n
                            _ci['Subtotal'] = _qty_n * float(_ci['Precio Unitario'])
                            break
                    if '_apply_qty' in st.query_params:
                        del st.query_params['_apply_qty']
                    st.session_state.counter += 1
                    st.rerun()
            if _del_clicked is not None:
                _del_nm = st.session_state.carrito[_del_clicked]['Item']
                st.session_state.carrito = [i for i in st.session_state.carrito if i['Item'] != _del_nm]
                st.session_state.pop('_item_pendiente_eliminar', None)
                st.session_state.counter += 1
                st.rerun()

        _cat_filtro_activo = st.query_params.get('_pres_cat', '')
        _df_cat = pd.DataFrame(st.session_state.carrito)
        # Las cards reflejan el MISMO margen que la tabla: con margen activo se
        # recalcula el subtotal efectivo por ítem, salvo las categorías de costo
        # fijo (SERVICIOS/VARIOS), que conservan su precio real sin margen.
        _aplica_mg_cards = (st.session_state.modo_admin
                            or (st.session_state.margen > 0 and st.session_state.get('es_supervisor')))
        if _aplica_mg_cards:
            _mg_cards = st.session_state.margen
            _df_cat['_sub_efectivo'] = _df_cat.apply(
                lambda r: r['Cantidad'] * aplicar_margen_item(r['Precio Unitario'], _mg_cards, r.get('Categoria')),
                axis=1)
        else:
            _df_cat['_sub_efectivo'] = _df_cat['Subtotal']
        _cat_colors = ['#3b82f6','#10b981','#f59e0b','#8b5cf6','#ef4444',
                       '#06b6d4','#f97316','#84cc16','#ec4899','#6366f1',
                       '#14b8a6','#eab308','#dc2626','#7c3aed','#0ea5e9']
        _cats_summary = (
            _df_cat.groupby('Categoria')
            .agg(items=('Item', 'count'), cantidades=('Cantidad', 'sum'), subtotal=('_sub_efectivo', 'sum'))
            .reset_index().sort_values('Categoria')
        )
        # Preparar datos de categorías para el componente unificado
        _cats_data = []
        for _ci, (_, _crow) in enumerate(_cats_summary.iterrows()):
            _cc = _cat_colors[_ci % len(_cat_colors)]
            _cats_data.append({
                'cat': str(_crow['Categoria']),
                'color': _cc,
                'sub': f"${_crow['subtotal']:,.0f}".replace(',', '.'),
                'subtotal_raw': float(_crow['subtotal']),
                'items': int(_crow['items']),
                'cant': int(_crow['cantidades']),
                'costo_fijo': es_categoria_costo_fijo(_crow['Categoria']),
            })
        # ── MOSAIC CARDS — anchos proporcionales al valor (2 filas si >4 categorías) ──
        def _hex_to_rgba(h, a):
            r, g, b = int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16)
            return f'rgba({r},{g},{b},{a})'

        # Ordenar por valor descendente para efecto mosaico
        _cats_sorted = sorted(_cats_data, key=lambda x: x['subtotal_raw'], reverse=True)
        _n = len(_cats_sorted)

        # Distribuir en filas: 1 fila si ≤4 categorías, 2 filas con balance por peso visual (^0.3) si >4
        if _n <= 4:
            _mosaic_rows = [_cats_sorted]
        else:
            _row1, _row2 = [], []
            _s1, _s2 = 0.0, 0.0
            for _mc in _cats_sorted:
                _w = _mc['subtotal_raw'] ** 0.3  # peso visual muy comprimido
                if _s1 <= _s2:
                    _row1.append(_mc); _s1 += _w
                else:
                    _row2.append(_mc); _s2 += _w
            _mosaic_rows = [r for r in [_row1, _row2] if r]

        _cards_css = (
            '<style>'
            "@import url('https://fonts.googleapis.com/css2?family=Montserrat:wght@700;800&display=swap');"
            # pres-cards es un contenedor flex-wrap (las cards fluyen y envuelven en
            # filas). Las mosaic-row son display:contents → NO agrupan en el layout,
            # así el reorden A-Z/Monto se hace con CSS `order` SIN mover nodos del DOM
            # (mover nodos que React controla = crash removeChild al cambiar el margen).
            '.pres-cards{display:flex;flex-direction:row;flex-wrap:wrap;gap:5px;padding:4px 0 10px 0;align-items:stretch;}'
            '.mosaic-row{display:contents;}'
            '._pres_card{border-radius:7px;padding:7px 11px;min-width:135px;cursor:pointer;'
            'transition:background .13s,border .13s;box-sizing:border-box;'
            'display:flex;flex-direction:column;align-items:flex-start;}'
            '._pres_card:hover{opacity:.85;}'
            '.pres-cname{font-family:"Montserrat",sans-serif;font-size:11px;font-weight:700;'
            'text-transform:uppercase;letter-spacing:.05em;margin-bottom:2px;'
            'white-space:nowrap;overflow:hidden;text-overflow:ellipsis;width:100%;}'
            '.pres-csub{font-family:"Montserrat",sans-serif;font-size:13px;font-weight:800;'
            'color:#0f172a;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;width:100%;}'
            '.pres-civa{font-family:"Montserrat",sans-serif;font-size:9px;font-weight:400;'
            'color:#94a3b8;margin-left:4px;vertical-align:baseline;}'
            '.pres-cmeta{font-size:10px;color:#64748b;margin-top:3px;white-space:nowrap;'
            'overflow:hidden;text-overflow:ellipsis;width:100%;}'
            '.ec-ord{display:flex;align-items:center;justify-content:flex-end;gap:7px;margin:2px 0 4px 0;}'
            '.ec-ord-lbl{font-size:10.5px;color:#94a3b8;font-weight:500;font-family:"Montserrat",sans-serif;}'
            '.ec-ord-seg{display:inline-flex;background:#e2e8f0;border-radius:999px;padding:2px;gap:2px;}'
            '.ec-ord-opt{border:none;background:transparent;font-family:"Montserrat",sans-serif;font-size:10.5px;'
            'font-weight:600;color:#64748b;border-radius:999px;padding:3px 10px;cursor:pointer;line-height:1.35;}'
            '.ec-ord-opt.on{background:#fff;color:#0f172a;font-weight:700;box-shadow:0 1px 2px rgba(15,23,42,.12);}'
            # Cinta diagonal "Costo fijo" (esquina inf. derecha) para SERVICIOS/VARIOS
            # (categorías sin margen). Va abajo para no tapar el monto de la card.
            '.pres-fijo{position:relative;overflow:hidden;}'
            '.pres-ribbon{position:absolute;width:104px;bottom:12px;right:-28px;transform:rotate(-45deg);'
            'text-align:center;background:#475569;color:#fff;padding:3px 0;z-index:3;pointer-events:none;'
            'font-family:"Montserrat",sans-serif;font-size:7px;font-weight:800;line-height:1.2;'
            'text-transform:uppercase;letter-spacing:.06em;white-space:nowrap;'
            'box-shadow:0 -1px 3px rgba(15,23,42,.22);}'
            '</style>'
        )
        # Toggle Monto | A-Z (esquina superior derecha de las cards).
        _pres_ord_html = (
            '<div class="ec-ord" id="pres-ord">'
            '<span class="ec-ord-lbl">Ordenar por</span>'
            '<div class="ec-ord-seg">'
            '<button type="button" class="ec-ord-opt on" data-mode="az">A&#8209;Z</button>'
            '<button type="button" class="ec-ord-opt" data-mode="monto">Monto</button>'
            '</div></div>'
        )
        _cards_html_md = _pres_ord_html + '<div class="pres-cards">'
        _ord_i = 0
        for _ri, _row in enumerate(_mosaic_rows):
            # Escala ^0.3: ratio max ~4x, cards grandes ceden espacio a las pequeñas
            _row_max_p = max((c['subtotal_raw'] ** 0.3 for c in _row), default=1) or 1
            _cards_html_md += '<div class="mosaic-row">'
            for _c in _row:
                _col = _c['color']
                # El resaltado del filtro activo + el ✓ los pone el CSS inyectado en
                # el <head> del documento PADRE (ids _pres_actcss/_pres_ordcss), NO el
                # JS tocando los nodos de la card. Streamlit renderiza este st.markdown
                # con react-markdown (árbol de fibers), así que mutar textContent/style
                # de las cards hace que React reconcilie sobre nodos cambiados y mezcle
                # el texto en la card equivocada (valor → "Varios", cinta → otra cat).
                # Por eso la card SIEMPRE sale en su estado base y el activo es CSS.
                _bg  = '#fff'
                _brd = f'1.5px solid {_hex_to_rgba(_col, 0.3)}'
                _dcat = _c['cat'].replace('"', '&quot;')
                _grow = max(1, round((_c['subtotal_raw'] ** 0.3) / _row_max_p * 1000))
                _ni = _c['items']; _nu = _c['cant']
                _meta_txt = f"{_ni} {'ítem' if _ni==1 else 'ítems'} · {_nu} {'ud.' if _nu==1 else 'uds.'}"
                _fijo = _c.get('costo_fijo')
                _cls_fijo = ' pres-fijo' if _fijo else ''
                _ribbon = '<div class="pres-ribbon">Costo fijo</div>' if _fijo else ''
                # data-ord/data-row/data-grow → el toggle A-Z reordena con `order`
                # vía CSS inyectado (#_pres_ordcss), sin mover nodos del DOM.
                _cards_html_md += (
                    f'<div class="_pres_card{_cls_fijo}" data-catpres="{_dcat}" data-colorpres="{_col}"'
                    f' data-ord="{_ord_i}" data-row="{_ri}" data-grow="{_grow}" data-w="{_c["subtotal_raw"]}"'
                    f' style="background:{_bg};border:{_brd};border-left:4px solid {_col};'
                    f'flex:{_grow} {_grow} 0;">'
                    f'{_ribbon}'
                    f'<div class="pres-cname" style="color:{_col};">{_c["cat"]}</div>'
                    f'<div class="pres-csub">{_c["sub"]}<span class="pres-civa">s/IVA</span></div>'
                    f'<div class="pres-cmeta">{_meta_txt}</div>'
                    f'</div>'
                )
                _ord_i += 1
            _cards_html_md += '</div>'
        _cards_html_md += '</div>'
        st.markdown(_cards_css + _cards_html_md, unsafe_allow_html=True)
        # Wiring del toggle (opera sobre el documento padre, donde viven las cards).
        # Nonce por run → el iframe se re-ejecuta en cada rerun y re-aplica el modo
        # guardado (si no, al filtrar volvería a Monto). height=0 → no ocupa espacio.
        import time as _t_ord
        components.html(
            "<script>(function(){var PD=window.parent.document,K='ec_ord_pres2';"
            # Reordena con CSS `order` pero vía un <style> inyectado en el <head> del
            # PADRE (#_pres_ordcss), NUNCA tocando el style de las cards: Streamlit las
            # renderiza con react-markdown (fibers) y mutar sus nodos corrompe el árbol
            # al reconciliar (valor/cinta terminan en la card equivocada).
            # az → orden alfabético; monto → sin reglas (orden del DOM = mosaico).
            "function _esc(s){return String(s).replace(/[\"\\\\]/g,'\\\\$&');}"
            "function layout(mode){var c=PD.querySelector('.pres-cards');if(!c)return false;"
            "var cs=[].slice.call(c.querySelectorAll('._pres_card'));if(!cs.length)return false;"
            "var st=PD.getElementById('_pres_ordcss');"
            "if(!st){st=PD.createElement('style');st.id='_pres_ordcss';(PD.head||PD.documentElement).appendChild(st);}"
            "if(mode==='az'){var sorted=cs.slice().sort(function(a,b){var x=(a.getAttribute('data-catpres')||'').toLowerCase(),"
            "y=(b.getAttribute('data-catpres')||'').toLowerCase();return x<y?-1:x>y?1:0;});"
            "var css='';sorted.forEach(function(cd,i){css+='._pres_card[data-catpres=\"'+_esc(cd.getAttribute('data-catpres')||'')+'\"]{order:'+i+'!important;}';});"
            "st.textContent=css;}"
            "else{st.textContent='';}return true;}"
            "function apply(){var box=PD.getElementById('pres-ord');if(!box)return false;var m='az';"
            "try{m=window.parent.sessionStorage.getItem(K)||'az';}catch(e){}"
            "box.querySelectorAll('[data-mode]').forEach(function(b){b.classList.toggle('on',b.getAttribute('data-mode')===m);});"
            "return layout(m);}"
            "function bind(){var box=PD.getElementById('pres-ord');if(!box)return;"
            "box.querySelectorAll('[data-mode]').forEach(function(b){if(b.__b)return;b.__b=1;"
            "b.addEventListener('click',function(){var m=b.getAttribute('data-mode');"
            "try{window.parent.sessionStorage.setItem(K,m);}catch(e){}"
            "box.querySelectorAll('[data-mode]').forEach(function(x){x.classList.toggle('on',x===b);});layout(m);});});}"
            "var tr=0;function go(){var ok=apply();bind();if(!ok&&tr++<25){setTimeout(go,60);}}"
            "go();})();</script>"
            f"<!--{_t_ord.time()}-->",
            height=0,
        )

        carrito_df = pd.DataFrame(st.session_state.carrito)
        subtotal_base = carrito_df["Subtotal"].sum()

        if st.session_state.modo_admin or (st.session_state.margen > 0 and st.session_state.get('es_supervisor')):
            carrito_df_con_margen = carrito_df.copy()
            _mg_tbl = st.session_state.margen
            # Margen por ítem: SERVICIOS/VARIOS (costo fijo) quedan a precio real.
            carrito_df_con_margen["Precio Unitario"] = carrito_df_con_margen.apply(
                lambda r: aplicar_margen_item(r["Precio Unitario"], _mg_tbl, r.get("Categoria")), axis=1)
            carrito_df_con_margen["Subtotal"] = carrito_df_con_margen["Cantidad"] * carrito_df_con_margen["Precio Unitario"]
            subtotal_general = carrito_df_con_margen["Subtotal"].sum()
        else:
            carrito_df_con_margen = carrito_df.copy()
            subtotal_general = subtotal_base

        iva = subtotal_general * 0.19
        total = subtotal_general + iva
        margen_valor = subtotal_general - subtotal_base
        tiene_margen = st.session_state.margen > 0
        comision_vendedor = subtotal_general * 0.025 if (st.session_state.modo_admin and tiene_margen) else 0
        comision_supervisor = subtotal_general * 0.008 if (st.session_state.modo_admin and tiene_margen) else 0
        total_comisiones = comision_vendedor + comision_supervisor
        utilidad_real = margen_valor - total_comisiones if (st.session_state.modo_admin and tiene_margen) else 0

        # ── Desglose SOLO VISUAL de las cards de Métricas (no toca lo guardado) ──
        # Costo base = todo lo que lleva margen (todas las categorías menos
        # SERVICIOS/VARIOS); servicios y varios = costo fijo, se muestran aparte.
        def _suma_cat(_nombre):
            if "Categoria" not in carrito_df.columns:
                return 0.0
            _m = carrito_df["Categoria"].apply(lambda c: str(c if c is not None else '').strip().lower() == _nombre)
            return float(pd.to_numeric(carrito_df.loc[_m, "Subtotal"], errors="coerce").fillna(0).sum())
        costo_servicios = _suma_cat('servicios')
        costo_varios = _suma_cat('varios')
        costo_base_margen = float(subtotal_base) - costo_servicios - costo_varios
        # Comisiones EXCLUYENTES: la venta es de un vendedor planta O de uno freelance.
        _com_activa = st.session_state.modo_admin and tiene_margen
        comision_planta = subtotal_general * 0.025 if _com_activa else 0
        comision_freelance = subtotal_general * 0.03 if _com_activa else 0
        utilidad_planta = margen_valor - comision_planta if _com_activa else 0
        utilidad_freelance = margen_valor - comision_freelance if _com_activa else 0

        _color_map_tbl = {c['cat']: c['color'] for c in _cats_data}
        _tbl_df = carrito_df_con_margen.copy()
        _tbl_df["P. Unit + IVA"]  = _tbl_df["Precio Unitario"].apply(lambda x: formato_clp(round(x * 1.19)))
        _tbl_df["Subtotal + IVA"] = _tbl_df["Subtotal"].apply(lambda x: formato_clp(round(x * 1.19)))
        _tbl_df["Precio Unitario"] = _tbl_df["Precio Unitario"].apply(formato_clp)
        _tbl_df["Subtotal"]        = _tbl_df["Subtotal"].apply(formato_clp)
        _tbl_df["Cantidad"]        = pd.to_numeric(_tbl_df["Cantidad"], errors="coerce").fillna(0).astype(int)
        _pend_name  = ''  # popup es HTML en iframe, no usa session_state

        # ── BARRA DE BÚSQUEDA + TABLA en un solo components.html() con filas pre-construidas ──
        # Las filas van DENTRO del iframe: onclick funciona sin que Streamlit las elimine.
        # Header: TOTAL NETO = subtotal con margen (sin IVA), el mismo de la card roja.
        _total_hdr_fmt = '$' + '{:,.0f}'.format(subtotal_general).replace(',', '.')
        _cf_js   = _json.dumps(_cat_filtro_activo or '', ensure_ascii=False)
        _edit_js = 'true' if not es_solo_lectura else 'false'
        _pend_js = _json.dumps(_pend_name, ensure_ascii=False)
        # El botón "Descargar CSV" (toolbar y menú contextual) NO se muestra a
        # ejecutivos. Fullscreen sí para todos.
        _es_ejecutivo_pres = st.session_state.get('rol_usuario', 'ejecutivo') == 'ejecutivo'
        _cancsv_js = 'false' if _es_ejecutivo_pres else 'true'
        _csvbtn_html = ('' if _es_ejecutivo_pres else
            '<button id="_pp_csvbtn" type="button" title="Descargar tabla como CSV">'
            '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" '
            'stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>'
            '<polyline points="7 10 12 15 17 10"/><line x1="12" x2="12" y1="15" y2="3"/></svg></button>')

        def _hesc(s): return s.replace('&','&amp;').replace('<','&lt;').replace('>','&gt;')
        def _aesc(s): return _hesc(s).replace('"','&quot;')

        _rows_html = ''
        for _tidx, (_, _r) in enumerate(_tbl_df.iterrows()):
            _cat  = str(_r['Categoria'])
            _item = str(_r['Item'])
            _color = _color_map_tbl.get(_cat, '#6366f1')
            _ri, _gi, _bi = int(_color[1:3], 16), int(_color[3:5], 16), int(_color[5:7], 16)
            _bbg = f'rgba({_ri},{_gi},{_bi},0.12)'
            _raw_pu = float(carrito_df_con_margen['Precio Unitario'].iloc[_tidx])
            _cls = 'editable' if not es_solo_lectura else ''
            _onclick = ''  # editar/eliminar ahora con click derecho (menú contextual)
            _cursor  = 'cursor:context-menu;' if not es_solo_lectura else ''
            _hint    = '<span class="hint">clic derecho para editar</span>' if not es_solo_lectura else ''
            _rows_html += (
                f'<tr class="{_cls.strip()}" data-cat="{_aesc(_cat)}" data-item="{_aesc(_item)}" data-idx="{_tidx}" data-qty="{_r["Cantidad"]}" data-price-raw="{_raw_pu:.2f}" data-price="{_aesc(str(_r["Precio Unitario"]))}" {_onclick.strip()} style="{_cursor}">'
                f'<td><span class="badge" style="background:{_bbg};color:{_color};">{_hesc(_cat)}</span></td>'
                f'<td><span class="item-n">{_hesc(_item)}</span>{_hint}</td>'
                f'<td class="r mono">{_r["Cantidad"]}</td>'
                f'<td class="r mono">{_r["Precio Unitario"]}</td>'
                f'<td class="r mono bold">{_r["Subtotal"]}</td>'
                f'<td class="r mono muted">{_r["P. Unit + IVA"]}</td>'
                f'<td class="r mono muted">{_r["Subtotal + IVA"]}</td>'
                f'</tr>'
            )

        _n_tbl = len(_tbl_df)
        _tbl_h = max(120, min(_n_tbl * 42 + 54, 460))
        _iframe_total_h = 46 + 8 + _tbl_h

        if es_solo_lectura:
            st.caption("&#128274; Vista de solo lectura")

        _tbl_html = ("""<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>
@import url('https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:ital,wght@0,300;0,400;0,500;0,600;0,700;0,800;1,300;1,400;1,500;1,600;1,700;1,800&family=Montserrat:wght@300;400;700;800;900&family=JetBrains+Mono:wght@400;500&display=swap');
*{box-sizing:border-box;margin:0;padding:0;}
html,body{height:IFRAMEHPX;overflow:hidden;font-family:'Plus Jakarta Sans','Segoe UI',sans-serif;}
#wrap{display:flex;flex-direction:column;height:100%;position:relative;}
#bar{display:flex;align-items:center;gap:8px;padding:4px 0;flex-shrink:0;height:46px;}
#search{flex:1;border:1.5px solid #e2e8f0;border-radius:7px;padding:6px 11px;font-size:0.84rem;
  font-family:inherit;outline:none;color:#1e293b;background:#f8fafc;
  transition:border-color .2s,box-shadow .2s;}
#search:focus{border-color:#5b7cfa;background:#fff;box-shadow:0 0 0 3px rgba(91,124,250,.1);}
#cnt{font-size:0.72rem;color:#94a3b8;white-space:nowrap;font-weight:600;min-width:64px;text-align:right;}
#_pp_fsbtn,#_pp_csvbtn{width:32px;height:30px;border:1px solid #e2e8f0;border-radius:7px;background:#fff;color:#475569;
  cursor:pointer;display:flex;align-items:center;justify-content:center;flex-shrink:0;padding:0;transition:all .15s;}
#_pp_fsbtn:hover,#_pp_csvbtn:hover{background:linear-gradient(135deg,#5b7cfa,#2563eb);color:#fff;border-color:transparent;box-shadow:0 4px 12px rgba(37,99,235,.3);}
#_pp_fsbtn svg,#_pp_csvbtn svg{width:16px;height:16px;display:block;}
html.fs, html.fs body, html.fs #wrap{height:100vh !important;}
#tbl-w{flex:1;overflow:auto;border:1px solid #e2e8f0;border-radius:10px;
  box-shadow:0 2px 6px rgba(0,0,0,.06);margin-top:4px;}
#tbl-w::-webkit-scrollbar{width:4px;height:4px;}
#tbl-w::-webkit-scrollbar-thumb{background:#cbd5e1;border-radius:3px;}
table{width:100%;border-collapse:collapse;font-size:0.875rem;table-layout:auto;}
thead th{background:linear-gradient(135deg,#1e2447 0%,#2a3060 100%);color:#fff;
  font-weight:900;font-size:0.72rem;letter-spacing:0.07em;text-transform:uppercase;
  padding:10px 12px;white-space:nowrap;position:sticky;top:0;z-index:2;text-align:left;}
thead th.r{text-align:right;}
tbody tr:nth-child(even){background:#f8fafc;}
tbody tr:nth-child(odd){background:#fff;}
tbody tr.editable:hover{background:#f5f7ff!important;}
tbody tr.pending{background:#fff4f4!important;box-shadow:inset 3px 0 0 #ef4444;}
tbody tr.ctx-active{background:#eef4ff!important;box-shadow:inset 3px 0 0 #2563eb;}
td{padding:8px 12px;border-bottom:1px solid #f0f2f8;vertical-align:middle;color:#3a4070;}
td.r{text-align:right;}
.badge{display:inline-block;padding:2px 7px;border-radius:20px;font-size:.68rem;
  font-weight:700;text-transform:uppercase;letter-spacing:.04em;white-space:nowrap;}
.item-n{font-weight:600;color:#1e293b;font-size:.82rem;line-height:1.35;}
.hint{font-size:.62rem;color:#94a3b8;font-style:italic;display:block;margin-top:1px;}
.mono{font-family:'Plus Jakarta Sans','Segoe UI',sans-serif;}
.bold{font-weight:700;color:#0f172a;}
.muted{color:#64748b;}
#pop{display:none;position:absolute;bottom:0;left:0;right:0;background:#fcebeb;
  border:1.5px solid #e24b4a;border-radius:14px 14px 0 0;padding:11px 13px 9px;z-index:100;
  font-family:'Plus Jakarta Sans','Segoe UI',sans-serif;}
#pop-hdr{display:flex;justify-content:space-between;align-items:center;margin-bottom:5px;}
#pop-cat{font-size:.6rem;font-weight:700;color:#a32d2d;text-transform:uppercase;letter-spacing:.08em;}
#pop-x{background:none;border:none;cursor:pointer;color:#a32d2d;font-size:.95rem;padding:0;line-height:1;}
#pop-name{font-size:.86rem;font-weight:700;color:#1e293b;margin-bottom:7px;line-height:1.3;}
#pop-cards{display:flex;gap:5px;margin-bottom:7px;}
.pc{flex:1;background:#fff;border:.5px solid #f09595;border-radius:7px;padding:5px 7px;text-align:center;}
.pc.hl{border-color:#e24b4a;}
.pc-l{font-size:.56rem;color:#a32d2d;font-weight:600;text-transform:uppercase;letter-spacing:.05em;}
.pc-v{font-size:.8rem;font-weight:700;color:#501313;margin-top:1px;}
.pc.hl .pc-v{color:#e24b4a;}
#pop-qty-row{display:flex;align-items:center;justify-content:center;gap:8px;margin-bottom:8px;}
#pop-qty-row button{width:28px;height:28px;border-radius:50%;border:1.5px solid #e24b4a;
  background:#fff;color:#a32d2d;font-size:1.05rem;font-weight:700;cursor:pointer;line-height:1;}
#pop-qty{width:54px;text-align:center;border:1.5px solid #e24b4a;border-radius:7px;
  padding:4px 5px;font-size:.95rem;font-weight:700;color:#501313;font-family:inherit;}
#pop-btns{display:flex;gap:6px;}
.pb{flex:1;padding:7px 3px;border-radius:7px;font-size:.75rem;font-weight:600;cursor:pointer;
  font-family:inherit;text-align:center;border:none;}
.pb-c{background:transparent;border:1px solid #f09595!important;color:#791f1f;}
.pb-a{background:#fff;border:1.5px solid #e24b4a!important;color:#a32d2d;}
.pb-d{background:#e24b4a;color:#fff;}
</style></head>
<body>
<div id="wrap">
<div id="bar">
  <svg width="14" height="14" fill="none" stroke="#94a3b8" stroke-width="2.2" viewBox="0 0 24 24"><circle cx="11" cy="11" r="8"/><path d="M21 21l-4.35-4.35"/></svg>
  <input id="search" type="text" placeholder="Filtrar por categoría o ítem..." autocomplete="off">
  <span id="cnt"></span>
  __CSVBTN__
  <button id="_pp_fsbtn" type="button" title="Pantalla completa"></button>
</div>
<div id="tbl-w">
<table>
<thead><tr>
  <th>Categoría</th><th>Ítem</th>
  <th class="r">Cant.</th><th class="r">P. Unitario</th>
  <th class="r">Subtotal</th><th class="r">P.Unit+IVA</th><th class="r">Sub+IVA</th>
</tr></thead>
<tbody>ROWSPLACEHOLDER</tbody>
</table>
</div>
</div>
<script>
(function(){
var CF=__CF__;var EM=__EM__;var PI=__PI__;var CANCSV=__CANCSV__;
var PD;try{PD=window.parent.document;}catch(e){return;}
function filterRows(){
  var q=document.getElementById('search').value.toLowerCase().trim();
  var rows=document.querySelectorAll('tbody tr[data-cat]');var vis=0;
  for(var i=0;i<rows.length;i++){
    var r=rows[i];
    var cat=(r.getAttribute('data-cat')||'').toLowerCase();
    var item=(r.getAttribute('data-item')||'').toLowerCase();
    var show=true;
    if(CF&&r.getAttribute('data-cat')!==CF)show=false;
    if(q&&cat.indexOf(q)<0&&item.indexOf(q)<0)show=false;
    r.style.display=show?'':'none';
    if(show)vis++;
  }
  var el=document.getElementById('cnt');
  if(el)el.textContent=vis+' ítem'+(vis!==1?'s':'');
}
function fmtClp(n){return '$ '+Math.round(n).toString().replace(/\B(?=(\d{3})+(?!\d))/g,'.');}
/* ── Menú contextual (click derecho) para editar/eliminar un ítem ─────
   Se renderiza en el documento PADRE (como en COTIZACIONES) para que el
   iframe no lo recorte y aparezca justo en el cursor. */
var _P=window.parent, _IFR=null;
try{ _IFR=window.frameElement; }catch(e){}
if(!_IFR){ try{ var _ifz=PD.querySelectorAll('iframe'); for(var _z=0;_z<_ifz.length;_z++){ if(_ifz[_z].contentWindow===window){_IFR=_ifz[_z];break;} } }catch(e){} }
var _CTXCSS="#_pp_ctxmenu{position:fixed;z-index:2147483000;width:250px;background:#fff;border:1px solid #e2e8f0;border-radius:14px;box-shadow:0 16px 44px rgba(15,23,42,.24);padding:12px 13px;font-family:'Plus Jakarta Sans','Segoe UI',sans-serif;}"
+"#_pp_ctxmenu .ppc-hd{display:flex;align-items:center;justify-content:space-between;margin-bottom:9px;}"
+"#_pp_ctxmenu .ppc-x{background:none;border:none;cursor:pointer;color:#94a3b8;padding:0;line-height:0;}"
+"#_pp_ctxmenu .ppc-x svg{width:15px;height:15px;} #_pp_ctxmenu .ppc-x:hover{color:#0f172a;}"
+"#_pp_ctxmenu .ppc-name{font-size:13.5px;font-weight:700;color:#0f172a;line-height:1.3;margin-bottom:11px;}"
+"#_pp_ctxmenu .ppc-lbl{font-size:11px;color:#64748b;font-weight:600;margin-bottom:6px;}"
+"#_pp_ctxmenu .ppc-qty{display:flex;align-items:center;gap:8px;margin-bottom:11px;}"
+"#_pp_ctxmenu .ppc-qbtn{width:32px;height:32px;border-radius:8px;border:1.5px solid #e2e8f0;background:#fff;color:#334155;cursor:pointer;display:flex;align-items:center;justify-content:center;padding:0;transition:all .12s;}"
+"#_pp_ctxmenu .ppc-qbtn svg{width:16px;height:16px;} #_pp_ctxmenu .ppc-qbtn:hover{border-color:#5b7cfa;color:#2563eb;background:#f5f7ff;}"
+"#_pp_ctxmenu .ppc-qv{flex:1;min-width:0;width:100%;box-sizing:border-box;text-align:center;font-size:16px;font-weight:800;color:#0f172a;border:1px solid #e2e8f0;border-radius:8px;padding:5px 0;background:#fff;font-family:inherit;outline:none;transition:border-color .12s,box-shadow .12s;}"
+"#_pp_ctxmenu .ppc-qv:focus{border-color:#5b7cfa;box-shadow:0 0 0 3px rgba(91,124,250,.15);}"
+"#_pp_ctxmenu .ppc-qv.bad{border-color:#e24b4a;box-shadow:0 0 0 3px rgba(226,75,74,.15);}"
+"#_pp_ctxmenu .ppc-sub{display:flex;align-items:center;justify-content:space-between;font-size:12px;color:#64748b;padding:8px 0;border-top:1px solid #f0f2f8;border-bottom:1px solid #f0f2f8;margin-bottom:11px;}"
+"#_pp_ctxmenu .ppc-sub b{font-weight:800;color:#0f172a;font-size:13px;}"
+"#_pp_ctxmenu .ppc-acts{display:flex;gap:8px;}"
+"#_pp_ctxmenu .ppc-apply{flex:1;height:34px;border:none;border-radius:9px;background:linear-gradient(135deg,#5b7cfa,#2563eb);color:#fff;cursor:pointer;display:flex;align-items:center;justify-content:center;gap:6px;font-size:13px;font-weight:700;font-family:inherit;}"
+"#_pp_ctxmenu .ppc-apply svg{width:15px;height:15px;} #_pp_ctxmenu .ppc-apply:hover{filter:brightness(1.07);}"
+"#_pp_ctxmenu .ppc-del{width:40px;height:34px;border-radius:9px;background:#fee2e2;color:#dc2626;border:1px solid #fecaca;cursor:pointer;display:flex;align-items:center;justify-content:center;padding:0;transition:all .12s;}"
+"#_pp_ctxmenu .ppc-del svg{width:15px;height:15px;} #_pp_ctxmenu .ppc-del:hover{background:#dc2626;color:#fff;border-color:#dc2626;}"
+"#_pp_ctxmenu .ppc-hint{font-size:10px;color:#94a3b8;text-align:center;margin-top:9px;}"
+"#_pp_ctxmenu .ppc-tsep{height:1px;background:#f0f2f8;margin:10px -13px 6px;}"
+"#_pp_ctxmenu .ppc-tool{display:flex;align-items:center;gap:10px;padding:9px 6px;border-radius:8px;cursor:pointer;font-size:12.5px;font-weight:600;color:#475569;}"
+"#_pp_ctxmenu .ppc-tool svg{width:16px;height:16px;flex-shrink:0;} #_pp_ctxmenu .ppc-tool:hover{background:#f1f5f9;color:#0f172a;}";
function _ctxCss(){ if(PD.getElementById('_pp_ctxcss'))return; var s=PD.createElement('style'); s.id='_pp_ctxcss'; s.textContent=_CTXCSS; PD.head.appendChild(s); }
function _closeCtx(){
  var m=PD.getElementById('_pp_ctxmenu'); if(m) m.remove();
  if(_P._ppCtxDoc){ PD.removeEventListener('mousedown',_P._ppCtxDoc,true); _P._ppCtxDoc=null; }
  if(_P._ppCtxKey){ PD.removeEventListener('keydown',_P._ppCtxKey,true); _P._ppCtxKey=null; }
  document.querySelectorAll('tbody tr.ctx-active').forEach(function(r){r.classList.remove('ctx-active');});
}
function _esc(s){return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');}
function _openCtx(tr,px,py){
  _closeCtx(); _ctxCss();
  var idx=tr.getAttribute('data-idx');
  var cat=tr.getAttribute('data-cat')||'';
  var name=tr.getAttribute('data-item')||'';
  var price=parseFloat(tr.getAttribute('data-price-raw')||'0')||0;
  var qty=parseInt(tr.getAttribute('data-qty')||'1')||1;
  var badge=tr.querySelector('.badge'); var bstyle=badge?(badge.getAttribute('style')||''):'';
  // El editor de cantidad / eliminar solo va cuando el presupuesto es editable
  // (EM). Las herramientas (CSV/Fullscreen) van SIEMPRE, incluso en solo lectura.
  var _editHtml = !EM ? '' : (
     '<div class="ppc-lbl">Cantidad</div>'
    +'<div class="ppc-qty"><button class="ppc-qbtn" data-a="m" title="Disminuir"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14"/></svg></button>'
    +'<input class="ppc-qv" type="text" inputmode="numeric" autocomplete="off" maxlength="6" title="Escribe la cantidad" value="'+qty+'">'
    +'<button class="ppc-qbtn" data-a="p" title="Aumentar"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14"/><path d="M12 5v14"/></svg></button></div>'
    +'<div class="ppc-sub"><span>Subtotal</span><b class="ppc-subv">'+fmtClp(price*qty)+'</b></div>'
    +'<div class="ppc-acts"><button class="ppc-apply"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6 9 17l-5-5"/></svg>Aplicar</button>'
    +'<button class="ppc-del" title="Eliminar &#237;tem"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></svg></button></div>');
  // Herramientas de la tabla (gris): Descargar CSV (oculto a ejecutivo) + Pantalla
  // completa. Mismas funciones que la toolbar (_ppDlCSV y el botón _pp_fsbtn).
  var _csvTool = !CANCSV ? '' : (
     '<div class="ppc-tool" data-tool="csv"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" x2="12" y1="15" y2="3"/></svg><span>Descargar CSV</span></div>');
  var _fsTool = '<div class="ppc-tool" data-tool="fs"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M8 3H5a2 2 0 0 0-2 2v3"/><path d="M21 8V5a2 2 0 0 0-2-2h-3"/><path d="M3 16v3a2 2 0 0 0 2 2h3"/><path d="M16 21h3a2 2 0 0 0 2-2v-3"/></svg><span>Pantalla completa</span></div>';
  var m=PD.createElement('div'); m.id='_pp_ctxmenu';
  m.innerHTML=
    '<div class="ppc-hd"><span style="'+_esc(bstyle)+';padding:2px 8px;border-radius:20px;font-size:10px;font-weight:800;letter-spacing:.04em;text-transform:uppercase;">'+_esc(cat)+'</span>'
    +'<button class="ppc-x" title="Cerrar"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg></button></div>'
    +'<div class="ppc-name">'+_esc(name)+'</div>'
    +_editHtml
    +'<div class="ppc-tsep"></div>'
    +_csvTool+_fsTool
    +'<div class="ppc-hint">Esc o clic fuera para cerrar</div>';
  PD.body.appendChild(m);
  var mw=m.offsetWidth||250, mh=m.offsetHeight||220, vw=_P.innerWidth||900, vh=_P.innerHeight||700;
  m.style.left=Math.max(8,Math.min(px,vw-mw-8))+'px';
  m.style.top=Math.max(8,Math.min(py,vh-mh-8))+'px';
  if(EM){
    var q=qty, qv=m.querySelector('.ppc-qv'), sv=m.querySelector('.ppc-subv');
    // La cantidad se puede ESCRIBIR a mano (solo dígitos, mínimo 1) o con +/-.
    function _rd(){ var d=String(qv.value||'').replace(/[^0-9]/g,''); return d?parseInt(d,10):0; }
    function upd(){ qv.value=q; qv.classList.remove('bad'); sv.textContent=fmtClp(price*q); }
    qv.addEventListener('input',function(){
      var d=String(qv.value||'').replace(/[^0-9]/g,'');
      if(qv.value!==d) qv.value=d;
      var n=d?parseInt(d,10):0;
      if(n>=1){ q=n; qv.classList.remove('bad'); sv.textContent=fmtClp(price*q); }
      else { qv.classList.add('bad'); sv.textContent=fmtClp(0); }
    });
    qv.addEventListener('blur',function(){ if(_rd()<1){ upd(); } });
    qv.addEventListener('focus',function(){ try{ qv.select(); }catch(e){} });
    m.querySelectorAll('.ppc-qbtn').forEach(function(b){ b.onclick=function(){ var n=_rd(); if(n>=1) q=n; if(b.getAttribute('data-a')==='p'){q++;} else if(q>1){q--;} upd(); }; });
    function _apply(){
      var n=_rd(); if(n<1){ qv.classList.add('bad'); qv.focus(); return; }
      q=n;
      try{ var u=new URL(_P.location.href); u.searchParams.set('_apply_qty', name+'|||'+q); _P.history.replaceState({},'',u.toString()); }catch(e){}
      var ab=PD.querySelector('.st-key-_apply_trg button'); if(ab) ab.click();
      _closeCtx();
    }
    m.querySelector('.ppc-apply').onclick=_apply;
    // Aplicar y +/- no le quitan el foco al campo: así un campo vacío no se
    // "rellena" en el blur con el último valor justo antes de aplicarlo.
    m.querySelectorAll('.ppc-apply,.ppc-qbtn').forEach(function(b){ b.addEventListener('mousedown',function(e){ e.preventDefault(); }); });
    qv.addEventListener('keydown',function(e){ if(e.key==='Enter'){ e.preventDefault(); _apply(); } });
    setTimeout(function(){ try{ qv.focus(); qv.select(); }catch(e){} },30);
    m.querySelector('.ppc-del').onclick=function(){
      var db=PD.querySelector('.st-key-_del_'+idx+' button'); if(db) db.click();
      _closeCtx();
    };
  }
  m.querySelector('.ppc-x').onclick=_closeCtx;
  var _ct=m.querySelector('[data-tool="csv"]'); if(_ct) _ct.onclick=function(){ _ppDlCSV(); _closeCtx(); };
  var _ft=m.querySelector('[data-tool="fs"]'); if(_ft) _ft.onclick=function(){ var fb=document.getElementById('_pp_fsbtn'); if(fb) fb.click(); _closeCtx(); };
  tr.classList.add('ctx-active');
  _P._ppCtxDoc=function(e){ if(!m.contains(e.target)) _closeCtx(); };
  _P._ppCtxKey=function(e){ if(e.key==='Escape') _closeCtx(); };
  setTimeout(function(){ PD.addEventListener('mousedown',_P._ppCtxDoc,true); PD.addEventListener('keydown',_P._ppCtxKey,true); },0);
}
var _tbEl=document.querySelector('tbody');
if(_tbEl){
  _tbEl.addEventListener('contextmenu',function(e){
    var tr=e.target.closest?e.target.closest('tr[data-idx]'):null; if(!tr) return;
    e.preventDefault();
    var rc=_IFR?_IFR.getBoundingClientRect():{left:0,top:0};
    _openCtx(tr, rc.left+e.clientX, rc.top+e.clientY);
  });
}
document.addEventListener('mousedown',function(e){
  if(e.button!==0) return;
  _closeCtx();
  /* En fullscreen el iframe cubre todo, así que un click dentro NO llega al
     documento padre y Streamlit no detecta el "click afuera" del popover de
     Margen. Lo cerramos clickeando su trigger si está abierto (.ec-mg-marker
     solo existe cuando el popover está abierto). */
  try{
    if(_P.document.querySelector('.ec-mg-marker')){
      var _mt=_P.document.querySelector('section[data-testid="stMain"] div[data-testid="stPopover"] button');
      if(_mt) _mt.click();
    }
  }catch(_e){}
});
var _twEl=document.getElementById('tbl-w'); if(_twEl) _twEl.addEventListener('scroll',_closeCtx);
_closeCtx();

/* ── Descargar tabla como CSV (descarga desde el padre; el iframe está
   sandboxed y bloquea descargas directas) ─────────────────────────── */
function _ppClean(s){ s=String(s==null?"":s); var sp=String.fromCharCode(32); s=s.split(String.fromCharCode(10)).join(sp); s=s.split(String.fromCharCode(13)).join(sp); s=s.split(String.fromCharCode(9)).join(sp); while(s.indexOf(sp+sp)>=0) s=s.split(sp+sp).join(sp); return s.trim(); }
function _ppCell(el){ var c=el.cloneNode(true); var hs=c.querySelectorAll(".hint,script,style,button,svg"); for(var i=0;i<hs.length;i++)hs[i].remove(); return _ppClean(c.innerText||c.textContent||""); }
function _ppCsvVal(v){ v=String(v==null?"":v); var q=String.fromCharCode(34),nl=String.fromCharCode(10); if(v.indexOf(q)>=0||v.indexOf(",")>=0||v.indexOf(";")>=0||v.indexOf(nl)>=0){ v=q+v.split(q).join(q+q)+q; } return v; }
function _ppDlCSV(){
  var t=document.querySelector("table"); if(!t)return;
  var rows=[]; var hs=t.querySelectorAll("thead th"); var hd=[]; for(var i=0;i<hs.length;i++)hd.push(_ppCell(hs[i])); rows.push(hd);
  var trs=t.querySelectorAll("tbody tr"); for(var j=0;j<trs.length;j++){ if(trs[j].style.display==="none")continue; var tds=trs[j].querySelectorAll("td"); if(!tds.length)continue; var r=[]; for(var k=0;k<tds.length;k++)r.push(_ppCell(tds[k])); rows.push(r); }
  var lines=[]; for(var mm=0;mm<rows.length;mm++){ var cols=[]; for(var nn=0;nn<rows[mm].length;nn++)cols.push(_ppCsvVal(rows[mm][nn])); lines.push(cols.join(",")); }
  var csv=String.fromCharCode(65279)+lines.join(String.fromCharCode(10));
  var dt=new Date(),pp=function(x){return (x<10?"0":"")+x;},fn="presupuesto_"+dt.getFullYear()+pp(dt.getMonth()+1)+pp(dt.getDate())+".csv";
  var blob=new _P.Blob([csv],{type:"text/csv;charset=utf-8;"}); var url=_P.URL.createObjectURL(blob);
  var a=_P.document.createElement("a"); a.href=url; a.download=fn; _P.document.body.appendChild(a); a.click();
  setTimeout(function(){ a.remove(); _P.URL.revokeObjectURL(url); },1500);
}
var _ppCsvB=document.getElementById("_pp_csvbtn"); if(_ppCsvB) _ppCsvB.onclick=_ppDlCSV;
function _escCss(s){return String(s).replace(/["\\\\]/g,'\\\\$&');}
function updateCards(){
  // NO se tocan los nodos de las cards (Streamlit las renderiza con react-markdown
  // = árbol de fibers; mutar su textContent/style hace que React reconcilie sobre
  // nodos cambiados y mezcle el texto en la card equivocada: el valor mostraba
  // "Varios"/"Servicios" y la cinta otra categoría). El resaltado del filtro activo
  // y el ✓ se expresan con un <style> inyectado en el <head> del padre.
  var st=PD.getElementById('_pres_actcss');
  if(!st){st=PD.createElement('style');st.id='_pres_actcss';(PD.head||PD.documentElement).appendChild(st);}
  if(!CF){st.textContent='';return;}
  var card=null,cs=PD.querySelectorAll('._pres_card');
  for(var i=0;i<cs.length;i++){if(cs[i].getAttribute('data-catpres')===CF){card=cs[i];break;}}
  if(!card){st.textContent='';return;}
  var color=card.getAttribute('data-colorpres')||'#6366f1';
  var r=parseInt(color.slice(1,3),16),g=parseInt(color.slice(3,5),16),b=parseInt(color.slice(5,7),16);
  var sel='._pres_card[data-catpres="'+_escCss(CF)+'"]';
  st.textContent=sel+'{background:rgba('+r+','+g+','+b+',0.15)!important;'
    +'border:2px solid '+color+'!important;border-left:4px solid '+color+'!important;}'
    +sel+' .pres-cname::after{content:" ✓";font-weight:800;}';
}
function toggleCF(cat){CF=(CF===cat)?'':cat;updateCards();filterRows();try{var u=new URL(window.parent.location.href);if(CF){u.searchParams.set('_pres_cat',CF);}else{u.searchParams.delete('_pres_cat');}window.parent.history.replaceState({},'',u.toString());}catch(e){}}
var _iid='iid_'+Math.random().toString(36).slice(2,8);
function attachCardListeners(){
  // Enlaza el click IN-PLACE (sin cloneNode+replaceChild). Reemplazar los nodos
  // de las cards corrompe el DOM que React controla: cuando el margen cambia el
  // valor de las cards, React intenta actualizarlas sobre nodos ya reemplazados
  // y lanza "removeChild: node is not a child". Bind directo + guard = sin crash.
  PD.querySelectorAll('._pres_card').forEach(function(el){
    if(el._pb===_iid)return;
    var cat=el.getAttribute('data-catpres');
    if(!cat)return;
    el._pb=_iid;
    if(el._pbh){try{el.removeEventListener('click',el._pbh);}catch(e){}}
    el._pbh=function(){toggleCF(el.getAttribute('data-catpres'));};
    el.addEventListener('click',el._pbh);
  });
}
function injectTotal(){
  var bar=PD.getElementById('_usr_header_bar');if(!bar)return;
  var ex=PD.getElementById('_hdr_total_cot');if(ex)ex.remove();
  var tf=__TH__;if(!tf)return;
  var d=PD.createElement('div');d.id='_hdr_total_cot';
  d.style.cssText='position:absolute;left:50%;top:50%;transform:translate(-50%,-50%);display:flex;flex-direction:column;align-items:center;justify-content:center;pointer-events:none;';
  d.innerHTML='<div style="font-size:0.58rem;font-weight:700;color:rgba(255,255,255,0.45);text-transform:uppercase;letter-spacing:0.12em;margin-bottom:2px;">Total neto</div>'
    +'<div style="font-size:1.25rem;font-weight:900;color:#fff;letter-spacing:-0.02em;font-family:Montserrat,sans-serif;line-height:1;">'+tf+'</div>';
  bar.appendChild(d);
}
document.getElementById('search').addEventListener('input',filterRows);
setTimeout(function(){attachCardListeners();updateCards();filterRows();injectTotal();},150);
setTimeout(function(){attachCardListeners();updateCards();filterRows();},500);
setTimeout(function(){attachCardListeners();updateCards();},1000);
setTimeout(injectTotal,1200);
setInterval(attachCardListeners,3000);
var _cObs=new MutationObserver(function(ms){var f=false;ms.forEach(function(m){m.addedNodes.forEach(function(n){if(n.nodeType===1&&((n.classList&&n.classList.contains('_pres_card'))||(n.querySelector&&n.querySelector('._pres_card'))))f=true;});});if(f){setTimeout(function(){attachCardListeners();updateCards();filterRows();},50);}});try{_cObs.observe(PD.body,{childList:true,subtree:true});}catch(e){}

/* ── Fullscreen del iframe (mismo z-index que COTIZACIONES: 999999) ──── */
(function(){
  var P=window.parent, IFR=null;
  try{ IFR=window.frameElement; }catch(e){}
  if(!IFR){ try{ var ifs=P.document.querySelectorAll('iframe'); for(var i=0;i<ifs.length;i++){ if(ifs[i].contentWindow===window){ IFR=ifs[i]; break; } } }catch(e){} }
  var EXP='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M8 3H5a2 2 0 0 0-2 2v3"/><path d="M21 8V5a2 2 0 0 0-2-2h-3"/><path d="M3 16v3a2 2 0 0 0 2 2h3"/><path d="M16 21h3a2 2 0 0 0 2-2v-3"/></svg>';
  var SHR='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 14h6v6"/><path d="M20 10h-6V4"/><path d="M14 10l7-7"/><path d="M3 21l7-7"/></svg>';
  var btn=document.getElementById('_pp_fsbtn');
  var PROPS=[['position','fixed'],['top','0'],['left','0'],['width','100vw'],['height','100vh'],['z-index','999999'],['border','none'],['border-radius','0'],['margin','0'],['background','#fff']];
  function isFS(){ return P._ppFsActive===true; }
  function apply(){
    if(!IFR) return;
    for(var i=0;i<PROPS.length;i++) IFR.style.setProperty(PROPS[i][0], PROPS[i][1], 'important');
    document.documentElement.classList.add('fs');
    try{ P.document.documentElement.classList.add('pp-fs'); }catch(e){}  /* corre Guardar/Margen a la izquierda (sin offset del sidebar) */
    P._ppFsActive=true;
    if(btn){ btn.innerHTML=SHR; btn.title='Salir de pantalla completa'; }
  }
  function remove(){
    if(IFR){ for(var i=0;i<PROPS.length;i++) IFR.style.removeProperty(PROPS[i][0]); }
    document.documentElement.classList.remove('fs');
    try{ P.document.documentElement.classList.remove('pp-fs'); }catch(e){}
    P._ppFsActive=false;
    if(btn){ btn.innerHTML=EXP; btn.title='Pantalla completa'; }
  }
  function toggle(){ if(isFS()) remove(); else apply(); }
  if(btn){ btn.onclick=toggle; btn.innerHTML= isFS()?SHR:EXP; }
  /* re-aplicar si venía en fullscreen (un rerun recreó el iframe) */
  if(isFS()) apply();
  /* Escape: en el iframe y (re-atado) en el parent para que funcione con foco fuera */
  document.addEventListener('keydown', function(e){ if(e.key==='Escape'&&isFS()) remove(); });
  try{
    if(P._ppFsEsc) P.document.removeEventListener('keydown', P._ppFsEsc, true);
    P._ppFsEsc=function(e){ if(e.key==='Escape'&&isFS()) remove(); };
    P.document.addEventListener('keydown', P._ppFsEsc, true);
  }catch(e){}
})();
})();
</script>
</body></html>"""
            .replace('__CF__', _cf_js)
            .replace('__EM__', _edit_js)
            .replace('__PI__', _pend_js)
            .replace('__CANCSV__', _cancsv_js)
            .replace('__CSVBTN__', _csvbtn_html)
            .replace('__TH__', _json.dumps(_total_hdr_fmt, ensure_ascii=False))
            .replace('IFRAMEHPX', str(_iframe_total_h) + 'px')
            .replace('ROWSPLACEHOLDER', _rows_html)
        )
        components.html(_tbl_html, height=_iframe_total_h, scrolling=False)

        st.markdown("---")
        # Ícono SVG (trash) en el botón Limpiar (reemplaza el emoticon que en
        # algunas fuentes se veía como "粒").
        st.markdown(
            '<style>.st-key-btn_limpiar_carrito button{display:inline-flex!important;'
            'align-items:center!important;justify-content:center!important;gap:7px!important;}'
            '.st-key-btn_limpiar_carrito button::before{content:""!important;flex-shrink:0!important;'
            'width:16px!important;height:16px!important;'
            'background:url("data:image/svg+xml,%3Csvg xmlns=\'http://www.w3.org/2000/svg\' '
            'width=\'16\' height=\'16\' viewBox=\'0 0 24 24\' fill=\'none\' stroke=\'%23475569\' '
            'stroke-width=\'2\' stroke-linecap=\'round\' stroke-linejoin=\'round\'%3E%3Cpath d=\'M3 6h18\'/%3E'
            '%3Cpath d=\'M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2\'/%3E'
            '%3C/svg%3E") no-repeat center/contain!important;}</style>',
            unsafe_allow_html=True,
        )
        col_btn_limpiar, _, _, _ = st.columns(4)
        with col_btn_limpiar:
            if not es_solo_lectura:
                st.button("Limpiar", key="btn_limpiar_carrito", use_container_width=True, on_click=limpiar_todo)
            else:
                st.button("Limpiar", key="btn_limpiar_carrito", use_container_width=True, disabled=True)

        datos_cliente_pdf = {
            "Nombre": st.session_state.nombre_input,
            "RUT": st.session_state.rut_display or '',
            "Correo": st.session_state.correo_input,
            "Teléfono": formatear_telefono(st.session_state.telefono_raw) if st.session_state.telefono_raw else '',
            "Dirección": st.session_state.direccion_input,
            "ComunaCliente": st.session_state.cliente_comuna or "",
            "RegionCliente": st.session_state.cliente_region or "",
            "DireccionProyecto": st.session_state.proyecto_direccion or "",
            "ComunaProyecto": st.session_state.proyecto_comuna or "",
            "RegionProyecto": st.session_state.proyecto_region or "",
            "TipoCliente": st.session_state.cliente_tipo or "natural",
            "EmpresaCliente": st.session_state.cliente_empresa or "",
            "RutEmpresa": st.session_state.cliente_rut_empresa or "",
            "Observaciones": st.session_state.observaciones_input,
        }
        nombre_asesor_final = st.session_state.asesor_seleccionado if st.session_state.asesor_seleccionado != "Seleccionar asesor" else ""
        datos_asesor_pdf = {
            "Nombre Ejecutivo": nombre_asesor_final,
            "Correo Ejecutivo": st.session_state.correo_asesor or "",
            "Teléfono Ejecutivo": st.session_state.telefono_asesor or "",
        }
        carrito_df_pdf = carrito_df_con_margen.copy()
        if not carrito_df_pdf.empty and 'Categoria' in carrito_df_pdf.columns:
            carrito_df_pdf = carrito_df_pdf.sort_values(['Categoria', 'Item'], ignore_index=True)
        margen_actual = st.session_state.margen
        numero_para_pdf = st.session_state.cotizacion_cargada if st.session_state.cotizacion_cargada else None

        if st.session_state.modo_admin and st.session_state.margen > 0:
            st.caption(f"*Precios calculados con margen del {_fmt_pct(st.session_state.margen)}%")

        st.markdown("---")
        st.markdown("#### Métricas")
        col_m1, col_m2, col_m3 = st.columns(3)
        total_productos = sum(item["Cantidad"] for item in st.session_state.carrito)
        categorias_unicas = len(set(item["Categoria"] for item in st.session_state.carrito))
        with col_m1:
            st.markdown(f'<div class="stats-card"><div class="stats-title">&#205;TEMS</div><div class="stats-number" style="color:#3b82f6;border:none;padding:0;">{len(st.session_state.carrito)}</div><div class="stats-desc">En presupuesto</div></div>', unsafe_allow_html=True)
        with col_m2:
            st.markdown(f'<div class="stats-card"><div class="stats-title">PRODUCTOS</div><div class="stats-number" style="color:#f59e0b;border:none;padding:0;">{total_productos}</div><div class="stats-desc">Unidades</div></div>', unsafe_allow_html=True)
        with col_m3:
            st.markdown(f'<div class="stats-card"><div class="stats-title">CATEGOR&#205;AS</div><div class="stats-number" style="color:#10b981;border:none;padding:0;">{categorias_unicas}</div><div class="stats-desc">Diferentes</div></div>', unsafe_allow_html=True)

        st.markdown("---")

        if st.session_state.modo_admin:
            _mg_pct = _fmt_pct(st.session_state.margen)
            _card_total = (
                '<div class="metric-card-special metric-card-total" style="padding:1.5rem;justify-content:space-between;">'
                '<div class="mc-rows">'
                f'<div class="mc-row"><span>Costo base:</span><span>{formato_clp(costo_base_margen)}</span></div>'
                f'<div class="mc-row"><span>+ Costo servicios:</span><span>{formato_clp(costo_servicios)}</span></div>'
                f'<div class="mc-row"><span>+ Costo varios:</span><span>{formato_clp(costo_varios)}</span></div>'
                f'<div class="mc-row"><span>+ Margen {_mg_pct}% (s/ base):</span><span>{formato_clp(margen_valor)}</span></div>'
                f'<div class="mc-row"><span>= Subtotal c/margen:</span><span>{formato_clp(subtotal_general)}</span></div>'
                f'<div class="mc-row"><span>+ IVA 19%:</span><span>{formato_clp(iva)}</span></div>'
                '</div>'
                '<div class="mc-foot">'
                f'<span class="mc-foot-lbl">{_ic_cot("dollar", "white", 18)}TOTAL + IVA</span>'
                f'<span class="mc-foot-val">{formato_clp(total)}</span>'
                '</div></div>')
            _card_com = (
                '<div class="metric-card-special metric-card-comisiones" style="padding:1.5rem;justify-content:space-between;">'
                '<div>'
                f'<div class="mc-head"><span class="mc-foot-lbl">{_ic_cot("coins", "white", 18)}COMISIONES EJECUTIVOS</span></div>'
                '<div class="mc-vend">'
                f'<div class="mc-vend-head"><span class="mc-vend-ic">{_ic_cot("planta", "white", 17)}</span>Vendedor planta</div>'
                f'<div class="mc-vend-big"><span>Comisión 2.5%</span><span>{formato_clp(comision_planta)}</span></div>'
                '</div>'
                '<div class="mc-vend">'
                f'<div class="mc-vend-head"><span class="mc-vend-ic">{_ic_cot("freelance", "white", 17)}</span>Vendedor freelance</div>'
                f'<div class="mc-vend-big"><span>Comisión 3.0%</span><span>{formato_clp(comision_freelance)}</span></div>'
                '</div>'
                '</div>'
                '<div class="mc-foot">'
                '<span class="mc-foot-note" style="text-align:left;">Se paga una u otra según quién vende</span>'
                '</div></div>')
            _card_util = (
                '<div class="metric-card-special metric-card-utilidad" style="padding:1.5rem;justify-content:space-between;">'
                '<div>'
                '<div class="mc-rows">'
                f'<div class="mc-row"><span>Margen bruto:</span><span>{formato_clp(margen_valor)}</span></div>'
                '</div>'
                '<div class="mc-vend">'
                f'<div class="mc-vend-head"><span class="mc-vend-ic">{_ic_cot("planta", "white", 17)}</span>Si vende vendedor planta</div>'
                f'<div class="mc-vend-row"><span>- Comisión 2.5%:</span><span>{formato_clp(comision_planta)}</span></div>'
                f'<div class="mc-vend-big"><span>Utilidad real</span><span>{formato_clp(utilidad_planta)}</span></div>'
                '</div>'
                '<div class="mc-vend">'
                f'<div class="mc-vend-head"><span class="mc-vend-ic">{_ic_cot("freelance", "white", 17)}</span>Si vende vendedor freelance</div>'
                f'<div class="mc-vend-row"><span>- Comisión 3.0%:</span><span>{formato_clp(comision_freelance)}</span></div>'
                f'<div class="mc-vend-big"><span>Utilidad real</span><span>{formato_clp(utilidad_freelance)}</span></div>'
                '</div>'
                '</div>'
                '<div class="mc-foot">'
                f'<span class="mc-foot-lbl">{_ic_cot("trending", "white", 18)}UTILIDAD REAL</span>'
                '<span class="mc-foot-note">Lo que queda<br>para la empresa</span>'
                '</div></div>')
            # Las 3 cards en UNA grilla → misma altura siempre (st.columns no estira).
            st.markdown('<div class="mc-grid">' + _card_total + _card_com + _card_util + '</div>',
                        unsafe_allow_html=True)
        else:
            col_t1, col_t2, col_t3 = st.columns([1, 2, 1])
            with col_t2:
                st.markdown(f'''
                <div class="metric-card-special metric-card-total" style="padding:1.5rem;display:flex;flex-direction:column;justify-content:space-between;">
                    <div style="color:rgba(255,255,255,0.85);font-size:0.9rem;font-family:Montserrat,sans-serif;">
                        <div style="display:flex;justify-content:space-between;margin-bottom:0.3rem;"><span>Costo base:</span><span>{formato_clp(subtotal_base)}</span></div>
                        <div style="display:flex;justify-content:space-between;"><span>+ IVA 19%:</span><span>{formato_clp(iva)}</span></div>
                    </div>
                    <div style="border-top:2px solid rgba(255,255,255,0.5);margin-top:1rem;padding-top:0.6rem;display:flex;justify-content:space-between;align-items:center;">
                        <span style="font-size:1.1rem;font-weight:900;color:white;font-family:Montserrat,sans-serif;letter-spacing:0.04em;display:inline-flex;align-items:center;">''' + _ic_cot("dollar", "white", 18) + f'''TOTAL + IVA</span>
                        <span style="font-size:2.2rem;font-weight:900;color:white;font-family:Montserrat,sans-serif;letter-spacing:-0.02em;">{formato_clp(total)}</span>
                    </div>
                </div>''', unsafe_allow_html=True)
            if st.session_state.margen > 0:
                st.info("&#128274; Los detalles de comisiones y utilidad solo est&#225;n disponibles para administradores.")
        # Espacio al final: los botones flotantes (Guardar / asistente / margen)
        # no tapan la parte de abajo de las cards al bajar del todo.
        st.markdown('<div class="ec-pres-endpad" style="height:120px;"></div>', unsafe_allow_html=True)
    else:
        st.info("&#128072; Agrega productos al presupuesto usando los controles de la izquierda")
        components.html("""<script>(function(){
try{
  var D=window.parent.document;
  var ex=D.getElementById('_hdr_total_cot');if(ex)ex.remove();
  var fab=D.querySelector('.st-key-btn_fab_guardar');if(fab)fab.style.display='none';
  var pp=D.getElementById('_prog_panel');if(pp)pp.style.display='none';
  var pm=D.getElementById('_prog_mini');if(pm)pm.style.display='none';
}catch(e){}
})();</script>""", height=0)

