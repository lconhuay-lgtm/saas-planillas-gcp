"""
Registro de gratificaciones en las variables del mes de pago y su historial.

El monto vive en VariablesMes.conceptos_json["GRATIFICACION (JUL/DIC)"], que es lo que
lee Cálculo de Planilla. Junto a él se guarda quién y cuándo lo registró, bajo una clave
con prefijo "_" que el motor de cálculo ignora.
"""
import datetime
import json

from infrastructure.database.models import PlanillaMensual, Trabajador, VariablesMes

CONCEPTO_GRATI = "GRATIFICACION (JUL/DIC)"
CLAVE_REGISTRO = "_grati_registro"
_HORA_PERU = datetime.timezone(datetime.timedelta(hours=-5))


def _conceptos(v) -> dict:
    try:
        return json.loads(v.conceptos_json or '{}')
    except (ValueError, TypeError):
        return {}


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
        historial.append({
            'periodo_key': v.periodo_key,
            'trabajador_id': t.id,
            'trabajador': t.nombres,
            'dni': t.num_doc,
            'monto': round(monto, 2),
            'fecha': sello.get('fecha') or None,
            'usuario': sello.get('usuario') or None,
            'estado_planilla': estados.get(v.periodo_key),
        })
    historial.sort(key=lambda h: h['trabajador'])
    historial.sort(key=lambda h: (h['periodo_key'][3:], h['periodo_key'][:2]), reverse=True)
    return historial
