"""
Repositorio de registros de compras (Rendicion de Cuentas).
Tablas: registro_compras
Buckets: facturas (facturas y actas)
"""
import json
import streamlit as st
from config.supabase import supabase_admin


@st.cache_data(ttl=30, show_spinner=False)
def obtener_registros_compra(cotizacion_numero: str) -> list:
    """Obtiene todos los registros de compra de una cotizacion, ordenados por fecha."""
    try:
        resp = supabase_admin.table("registro_compras") \
            .select("*") \
            .eq("cotizacion_numero", cotizacion_numero) \
            .order("fecha_registro", desc=False) \
            .execute()
        return resp.data or []
    except Exception:
        return []


@st.cache_data(ttl=30, show_spinner=False)
def obtener_items_comprados(cotizacion_numero: str) -> dict:
    """
    Consolida todos los registros y retorna, por ítem, la COBERTURA acumulada:
      {item_name: {real, adicional, diferencia, fecha, stock, stock_cantidad,
                   stock_units, bought_units}}
    - stock_units  = unidades que ya se tienen en stock (ahorro puro).
    - bought_units = unidades ya compradas (precio real > 0).
    Cada registro aporta unidades DISJUNTAS (stock y compra van en ítems
    separados), así que la cobertura total = stock_units + bought_units. El
    formulario compara esa cobertura contra la cantidad presupuestada para saber
    si el ítem está completo o si "falta comprar" algunas unidades.
    """
    try:
        return _consolidar_items(obtener_registros_compra(cotizacion_numero))
    except Exception:
        return {}


def _consolidar_items(registros) -> dict:
    """Consolida una lista de registros_compra (ya ordenados por fecha ASC) en el
    dict de cobertura por ítem que describe obtener_items_comprados. Pura (sin BD):
    la usan tanto la versión por-EP como la batcheada de COTIZACIONES."""
    try:
        comprados: dict = {}
        for reg in (registros or []):
            items = reg.get('items') or []
            if isinstance(items, str):
                try:
                    items = json.loads(items)
                except Exception:
                    items = []
            fecha = reg.get('fecha_registro', '')
            for it in items:
                nombre = str(it.get('item', ''))
                if not nombre:
                    continue
                real = float(it.get('precio_real', 0) or 0)
                adic = int(it.get('adicional', 0) or 0)
                es_stock = bool(it.get('stock', False))
                cant = int(float(it.get('cantidad', 1) or 1))
                # Unidades en stock de esta entrada (por defecto todas si no vino
                # stock_cantidad, p. ej. datos previos de stock "completo").
                stock_u = int(float(it.get('stock_cantidad', cant) or 0)) if es_stock else 0
                stock_u = max(0, min(cant, stock_u))
                # Unidades compradas (con precio) de esta entrada.
                bought_u = (cant - stock_u) if real > 0 else 0
                if not (es_stock or real > 0):
                    continue
                e = comprados.get(nombre)
                if not e:
                    e = {'real': 0, 'adicional': 0, 'diferencia': 0, 'fecha': fecha,
                         'stock': False, 'stock_cantidad': 0, 'stock_units': 0, 'bought_units': 0}
                    comprados[nombre] = e
                e['stock_units'] += stock_u
                e['bought_units'] += bought_u
                if es_stock:
                    e['stock'] = True
                if real > 0:
                    e['real'] = real          # último precio de compra conocido
                e['adicional'] = adic
                e['diferencia'] = it.get('diferencia', 0)
                e['fecha'] = fecha
                e['stock_cantidad'] = e['stock_units']   # compat
        return comprados
    except Exception:
        return {}


def guardar_registro_compra(
    cotizacion_numero: str,
    usuario: str,
    factura_url: str,
    factura_nombre: str,
    items: list,
    total_presupuestado: float,
    total_real: float
) -> tuple[bool, str | None]:
    """Guarda un registro de compra en la tabla registro_compras. Retorna (ok, error)."""
    try:
        balance = total_presupuestado - total_real
        data = {
            "cotizacion_numero": cotizacion_numero,
            "usuario_registro": usuario,
            "factura_url": factura_url or "",
            "factura_nombre": factura_nombre or "",
            "items": items,
            "total_presupuestado": total_presupuestado,
            "total_real": total_real,
            "balance": balance,
        }
        supabase_admin.table("registro_compras").insert(data).execute()
        invalidar_cache_compras()
        return True, None
    except Exception as e:
        return False, str(e)


def guardar_registro_compra_full(payload: dict) -> tuple[bool, str | None]:
    """Guarda un registro de compra COMPLETO (todos los campos del formulario de
    operaciones) con la service key. Usada por el guardado SERVER-SIDE: el
    navegador ya no hace POST a registro_compras (clave anon), sino que manda el
    payload a Python y este inserta con la service key (que ignora RLS).

    Escanea los campos de texto libres (defensa XSS/SQLi) y valida antes de
    insertar. El balance se recalcula en el servidor (no se confía en el cliente).
    Devuelve (ok, error)."""
    try:
        from utils.security import analizar_inputs
        p = payload or {}
        ep = str(p.get('cotizacion_numero', '') or '').strip()
        items = p.get('items') or []
        if not ep or not isinstance(items, list) or not items:
            return False, "Registro inválido (sin EP o sin ítems)."

        _bloquear, _ = analizar_inputs({
            'lugar_compra':   p.get('lugar_compra', ''),
            'observaciones':  p.get('observaciones', ''),
            'falto_retirar':  p.get('falto_retirar', ''),
            'usuario':        p.get('usuario_registro', ''),
        }, email=str(p.get('usuario_registro', '')), contexto=f'registro_compras:{ep}')
        if _bloquear:
            return False, "Contenido no permitido en el registro (posible inyección)."

        _tp = float(p.get('total_presupuestado', 0) or 0)
        _tr = float(p.get('total_real', 0) or 0)
        data = {
            'cotizacion_numero':    ep,
            'usuario_registro':     str(p.get('usuario_registro', '') or ''),
            'lugar_compra':         str(p.get('lugar_compra', '') or ''),
            'tipo_compra':          str(p.get('tipo_compra', '') or ''),
            'subtipo_compra':       str(p.get('subtipo_compra', '') or ''),
            'fecha_entrega_compra': str(p.get('fecha_entrega_compra', '') or ''),
            'falto_retirar':        str(p.get('falto_retirar', '') or ''),
            'observaciones':        str(p.get('observaciones', '') or ''),
            'factura_url':          str(p.get('factura_url', '') or ''),
            'factura_nombre':       str(p.get('factura_nombre', '') or ''),
            'items':                items,
            'total_presupuestado':  _tp,
            'total_real':           _tr,
            'balance':              _tp - _tr,
        }
        supabase_admin.table('registro_compras').insert(data).execute()
        invalidar_cache_compras()
        return True, None
    except Exception as e:
        return False, str(e)


def eliminar_registro_compra_full(reg_id) -> tuple[bool, str | None]:
    """Elimina POR COMPLETO un registro de compra (la 'factura'/compra) con la
    service key (RLS-safe). Los ítems de ese registro dejan de contar como
    comprados → vuelven a quedar pendientes. Devuelve (ok, error)."""
    try:
        if not reg_id:
            return False, "ID de registro inválido."
        supabase_admin.table('registro_compras').delete().eq('id', reg_id).execute()
        invalidar_cache_compras()
        return True, None
    except Exception as e:
        return False, str(e)


def actualizar_registro_compra_full(reg_id, payload: dict) -> tuple[bool, str | None]:
    """Actualiza un registro existente (corrección de errores de digitación:
    cantidad/precio_real, o quitar ítems; y lugar/observaciones/fecha). Recalcula
    los totales EN EL SERVIDOR (no se confía en el cliente) y escanea el texto
    libre (XSS/SQLi). Service key (RLS-safe). Devuelve (ok, error)."""
    try:
        from utils.security import analizar_inputs
        if not reg_id:
            return False, "ID de registro inválido."
        p = payload or {}
        items = p.get('items') or []
        if not isinstance(items, list):
            return False, "Ítems inválidos."

        _bloquear, _ = analizar_inputs({
            'lugar_compra':  p.get('lugar_compra', ''),
            'observaciones': p.get('observaciones', ''),
        }, email=str(p.get('usuario_registro', '')), contexto=f'editar_registro:{reg_id}')
        if _bloquear:
            return False, "Contenido no permitido en el registro (posible inyección)."

        # Recalcular totales en el servidor (mismo criterio que el formulario:
        # presupuestado = solo ítems normales; real = todos, incluidos adicionales).
        _tp = 0.0
        _tr = 0.0
        for _it in items:
            _c  = float(_it.get('cantidad', 1) or 1)
            _pr = float(_it.get('precio_real', 0) or 0)
            _pp = float(_it.get('precio_presupuestado', 0) or 0)
            _ad = float(_it.get('adicional', 0) or 0)
            _sin = bool(_it.get('sin_registro', False))
            _es_adic = bool(_it.get('es_adicional', False)) or _sin
            # Stock parcial: solo se pagaron (cant - stock_cantidad) unidades.
            _es_stk = bool(_it.get('stock', False))
            _stk_c = float(_it.get('stock_cantidad', _c) or 0) if _es_stk else 0.0
            _stk_c = max(0.0, min(_c, _stk_c))
            _purch = (_c - _stk_c) if _es_stk else _c
            _tr += _purch * _pr + _ad * _pr
            if not _es_adic:
                _tp += _c * _pp

        data = {
            'items':               items,
            'total_real':          _tr,
            'total_presupuestado': _tp,
            'balance':             _tp - _tr,
        }
        for _k in ('lugar_compra', 'observaciones', 'fecha_entrega_compra'):
            if _k in p:
                data[_k] = str(p.get(_k, '') or '')
        # Reemplazo de factura (solo si vino una URL nueva; la validación de que
        # pertenece al bucket se hace en el handler antes de llamar aquí).
        if p.get('factura_url'):
            data['factura_url'] = str(p.get('factura_url') or '')
            data['factura_nombre'] = str(p.get('factura_nombre') or '')

        supabase_admin.table('registro_compras').update(data).eq('id', reg_id).execute()
        invalidar_cache_compras()
        return True, None
    except Exception as e:
        return False, str(e)


# 5 min: TODAS las escrituras de compras llaman invalidar_cache_compras()
# (repo + botones de refresco de OPERACIONES), así que no queda desactualizado.
@st.cache_data(ttl=300, show_spinner=False)
def obtener_items_comprados_batch(eps: tuple) -> dict:
    """{ep: cobertura_por_item} para MUCHAS cotizaciones en UNA consulta (paginada
    de a 1000). Reemplaza el N+1 de la tabla de COTIZACIONES (antes 1 query por
    fila ≈ 209 queries). Mismo resultado que obtener_items_comprados(ep) por EP:
    se ordena por fecha_registro ASC y se agrupa preservando el orden.
    Si la consulta falla devuelve None (el llamador cae al modo por-EP)."""
    if not eps:
        return {}
    try:
        _eps = list(eps)
        regs: list = []
        _off = 0
        while True:
            _chunk = supabase_admin.table("registro_compras") \
                .select("cotizacion_numero,items,fecha_registro,id") \
                .in_("cotizacion_numero", _eps) \
                .order("fecha_registro", desc=False).order("id", desc=False) \
                .range(_off, _off + 999).execute().data or []
            regs.extend(_chunk)
            if len(_chunk) < 1000:
                break
            _off += 1000
        por_ep: dict = {}
        for r in regs:
            por_ep.setdefault(r.get("cotizacion_numero"), []).append(r)
        return {ep: _consolidar_items(rs) for ep, rs in por_ep.items()}
    except Exception:
        return None


def invalidar_cache_compras() -> None:
    """Limpia los cachés de lectura de compras (por-EP y batch) tras escribir."""
    for fn in (obtener_registros_compra, obtener_items_comprados, obtener_items_comprados_batch):
        try:
            fn.clear()
        except Exception:
            pass


def calcular_estado_compras(cotizacion_numero: str, productos_presupuesto: list,
                            comprados: dict | None = None) -> dict:
    """Calcula el estado de compras: porcentaje, adicionales, etc.
    `comprados`: cobertura ya calculada (p.ej. de obtener_items_comprados_batch);
    si es None se consulta por-EP como antes."""
    try:
        prods = [p for p in (productos_presupuesto or [])
                 if str(p.get('Categoria', '')).strip().lower() != 'varios']
        total_items = len(prods)
        if total_items == 0:
            return {'pct': 0, 'estado': 'Sin productos', 'comprados': 0, 'total': 0, 'adicionales': []}

        if comprados is None:
            comprados = obtener_items_comprados(cotizacion_numero)
        # Una línea cuenta como comprada si tiene cobertura (stock o compra) — mismo
        # criterio que el progreso del formulario y el % del dropdown, para que las
        # columnas COMPRAS estén sincronizadas. Redondeo a 1 decimal por lo mismo.
        items_comprados = sum(1 for p in prods if str(p.get('Item', '')) in comprados)
        adicionales = [v for k, v in comprados.items()
                       if not any(str(p.get('Item', '')) == k for p in prods)]

        pct = round(items_comprados / total_items * 100, 1)
        if items_comprados == 0:
            estado = 'Sin compras'
        elif pct >= 100:
            estado = '100% + adicionales' if adicionales else 'Compras 100%'
        else:
            estado = f'Compras al {pct}%'

        return {
            'pct': pct,
            'estado': estado,
            'comprados': items_comprados,
            'total': total_items,
            'adicionales': adicionales
        }
    except Exception:
        return {'pct': 0, 'estado': 'Error', 'comprados': 0, 'total': 0, 'adicionales': []}
