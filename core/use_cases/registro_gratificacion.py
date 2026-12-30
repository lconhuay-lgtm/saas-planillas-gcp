"""
Registro de gratificaciones en las variables del mes de pago y su historial.

El monto vive en VariablesMes.conceptos_json["GRATIFICACION (JUL/DIC)"], que es lo que
lee Cálculo de Planilla. Junto a él se guarda quién y cuándo lo registró, bajo una clave
con prefijo "_" que el motor de cálculo ignora.
"""
import datetime
import json

from core.use_cases.calculo_beneficios_sociales import tasa_bono_extraordinario
from infrastructure.database.models import PlanillaMensual, Trabajador, VariablesMes

CONCEPTO_GRATI = "GRATIFICACION (JUL/DIC)"
CLAVE_REGISTRO = "_grati_registro"
# Pago ya depositado (antes de la planilla de fin de mes): {"monto", "fecha", "usuario"}
CLAVE_PAGO = "_grati_pago"
# Línea de descuento de la boleta. El asiento contable la reconoce por este prefijo.
PREFIJO_DSCTO_PAGADA = "Gratificación pagada"
_HORA_PERU = datetime.timezone(datetime.timedelta(hours=-5))


def _conceptos(v) -> dict:
    try:
        return json.loads(v.conceptos_json or '{}')
    except (ValueError, TypeError):
        return {}


def pago_confirmado(conceptos: dict):
    """(monto, fecha "dd/mm/aaaa") del pago confirmado, o (0.0, "") si no hay."""
    pago = (conceptos or {}).get(CLAVE_PAGO) or {}
    try:
        return round(float(pago.get('monto', 0) or 0), 2), str(pago.get('fecha', '') or '')
    except (ValueError, TypeError, AttributeError):
        return 0.0, ''


def _exigir_planilla_abierta(db, empresa_id: int, periodo_key: str):
    p = db.query(PlanillaMensual.estado).filter_by(empresa_id=empresa_id, periodo_key=periodo_key).first()
    if p and p.estado == 'CERRADA':
        raise ValueError(
            f"La planilla de {periodo_key} está CERRADA. Un Supervisor debe reabrirla antes."
        )


def total_grati_con_bono(monto_grati: float, trabajador) -> float:
    """Gratificación + bonificación extraordinaria, con las tasas que usa la planilla."""
    bono = monto_grati * tasa_bono_extraordinario(bool(getattr(trabajador, 'eps', False)))
    return round(monto_grati + bono, 2)


def confirmar_pago(db, empresa_id: int, periodo_key: str, montos: dict, fecha: datetime.date,
                   usuario: str = None) -> int:
    """
    Marca como YA DEPOSITADA la gratificación de los trabajadores en `montos`
    ({trabajador_id: monto depositado}). La planilla del periodo la descontará.
    Lanza ValueError sin guardar nada si algún dato no es válido. Hace commit.
    """
    _exigir_planilla_abierta(db, empresa_id, periodo_key)
    cambios = []
    for trabajador_id, monto in montos.items():
        v = db.query(VariablesMes).filter_by(
            empresa_id=empresa_id, trabajador_id=trabajador_id, periodo_key=periodo_key).first()
        cj = _conceptos(v) if v else {}
        grati = float(cj.get(CONCEPTO_GRATI, 0) or 0)
        if grati <= 0:
            raise ValueError("Hay un trabajador sin gratificación registrada en este periodo.")
        t = db.query(Trabajador).filter_by(id=trabajador_id, empresa_id=empresa_id).first()
        maximo = total_grati_con_bono(grati, t)
        monto = round(float(monto or 0), 2)
        if not 0 < monto <= maximo + 0.01:
            raise ValueError(
                f"{t.nombres}: el monto depositado debe ser mayor que 0 y no superar S/ {maximo:,.2f}."
            )
        cj[CLAVE_PAGO] = {"monto": monto, "fecha": fecha.strftime('%d/%m/%Y'), "usuario": usuario or ""}
        cambios.append((v, cj))
    for v, cj in cambios:
        v.conceptos_json = json.dumps(cj)
    db.commit()
    return len(cambios)


def anular_pago(db, empresa_id: int, periodo_key: str) -> int:
    """Quita la confirmación de pago del periodo (la planilla volverá a no descontarla)."""
    _exigir_planilla_abierta(db, empresa_id, periodo_key)
    anulados = 0
    for v in db.query(VariablesMes).filter_by(empresa_id=empresa_id, periodo_key=periodo_key).all():
        cj = _conceptos(v)
        if cj.pop(CLAVE_PAGO, None) is not None:
            v.conceptos_json = json.dumps(cj)
            anulados += 1
    db.commit()
    return anulados


def registrar_gratificaciones(db, empresa_id: int, periodo_key: str, filas: list,
                              usuario: str = None) -> int:
    """
    Guarda el monto de cada fila calculada. Volver a registrar REEMPLAZA el monto (no suma).

    Lanza ValueError sin guardar nada si alguna fila es de un trabajador de otra empresa.
    Hace commit. Devuelve la cantidad de trabajadores registrados.
    """
    validas = [f for f in filas if f['_aplica'] and f['_monto_grati'] > 0]
    propios = {
        t_id for (t_id,) in
        db.query(Trabajador.id).filter(Trabajador.empresa_id == empresa_id).all()
    }
    if any(f['_trabajador_id'] not in propios for f in validas):
        raise ValueError(
            "Los resultados en pantalla son de otra empresa. Vuelva a presionar Calcular."
        )

    for f in validas:
        v = db.query(VariablesMes).filter_by(
            empresa_id=empresa_id, trabajador_id=f['_trabajador_id'], periodo_key=periodo_key,
        ).first()
        cj = _conceptos(v) if v else {}
        if (pago_confirmado(cj)[0] > 0
                and abs(float(cj.get(f['_concepto_key'], 0) or 0) - f['_monto_grati']) >= 0.01):
            raise ValueError(
                "La gratificación de este periodo ya tiene el pago confirmado. "
                "Anule la confirmación en el historial antes de cambiar los montos."
            )

    sello = {
        "fecha": datetime.datetime.now(_HORA_PERU).strftime('%d/%m/%Y %H:%M'),
        "usuario": usuario or "",
    }
    for f in validas:
        v = db.query(VariablesMes).filter_by(
            empresa_id=empresa_id, trabajador_id=f['_trabajador_id'], periodo_key=periodo_key,
        ).first()
        if not v:
            v = VariablesMes(
                empresa_id=empresa_id, trabajador_id=f['_trabajador_id'], periodo_key=periodo_key,
            )
            db.add(v)
        cj = _conceptos(v)
        cj[f['_concepto_key']] = round(f['_monto_grati'], 2)
        cj[CLAVE_REGISTRO] = sello
        v.conceptos_json = json.dumps(cj)
    db.commit()
    return len(validas)


def historial_gratificaciones(db, empresa_id: int) -> list:
    """
    Gratificaciones guardadas de la empresa, del periodo más reciente al más antiguo.
    Los registros anteriores a este historial no tienen fecha ni usuario (quedan en None).
    """
    estados = {
        p.periodo_key: p.estado for p in
        db.query(PlanillaMensual.periodo_key, PlanillaMensual.estado)
        .filter(PlanillaMensual.empresa_id == empresa_id).all()
    }
    consulta = (
        db.query(VariablesMes, Trabajador)
        .join(Trabajador, Trabajador.id == VariablesMes.trabajador_id)
        .filter(VariablesMes.empresa_id == empresa_id)
    )
    historial = []
    for v, t in consulta.all():
        cj = _conceptos(v)
        try:
            monto = float(cj.get(CONCEPTO_GRATI, 0) or 0)
        except (ValueError, TypeError):
            continue
        if monto <= 0:
            continue
        sello = cj.get(CLAVE_REGISTRO) or {}
        pago_monto, pago_fecha = pago_confirmado(cj)
        historial.append({
            'periodo_key': v.periodo_key,
            'trabajador_id': t.id,
            'trabajador': t.nombres,
            'dni': t.num_doc,
            'monto': round(monto, 2),
            'total': total_grati_con_bono(monto, t),
            'pago_monto': pago_monto,
            'pago_fecha': pago_fecha,
            'fecha': sello.get('fecha') or None,
            'usuario': sello.get('usuario') or None,
            'estado_planilla': estados.get(v.periodo_key),
        })
    historial.sort(key=lambda h: h['trabajador'])
    historial.sort(key=lambda h: (h['periodo_key'][3:], h['periodo_key'][:2]), reverse=True)
    return historial
