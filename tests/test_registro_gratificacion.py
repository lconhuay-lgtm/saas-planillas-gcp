"""
Registro de gratificaciones: guarda una sola vez, deja historial, la pantalla conserva el
resultado y no permite registrar trabajadores de otra empresa.

SEGURIDAD: usa SQLite temporal y se salta si el motor no es SQLite (el .env apunta a la base real).
"""
import datetime
import json
import os
import tempfile

import pytest

pytest.importorskip("sqlalchemy")
pytest.importorskip("streamlit")

# PyPDF2 solo se usa para cifrar PDFs al enviar correos; si no está instalado aquí, se simula.
try:
    import PyPDF2  # noqa: F401
except ImportError:
    import sys
    import types
    _stub = types.ModuleType("PyPDF2")
    _stub.PdfReader = _stub.PdfWriter = object
    sys.modules["PyPDF2"] = _stub

os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(tempfile.mkdtemp(), "test_reg_grati.db")

from infrastructure.database import connection  # noqa: E402

if not str(connection.engine.url).startswith("sqlite"):
    pytest.skip("El motor no es SQLite: se omite para no tocar una base real.", allow_module_level=True)

from infrastructure.database import models as m  # noqa: E402
from core.use_cases import registro_gratificacion as rg  # noqa: E402


@pytest.fixture
def db():
    m.Base.metadata.drop_all(bind=connection.engine)
    m.Base.metadata.create_all(bind=connection.engine)
    s = connection.SessionLocal()
    for eid, ruc in ((1, "20000000001"), (2, "20000000002")):
        s.add(m.Empresa(id=eid, ruc=ruc, razon_social=f"EMPRESA {eid}", regimen_laboral="Régimen General"))
        s.add(m.Trabajador(id=eid * 10, empresa_id=eid, num_doc=str(eid) * 8, nombres=f"TRABAJADOR {eid}",
                           sueldo_base=3000.0, situacion="ACTIVO", tipo_contrato="PLANILLA",
                           fecha_ingreso=datetime.date(2025, 1, 1)))
    s.add(m.ParametroLegal(**_parametros(1)))
    s.commit()
    yield s
    s.close()


def _parametros(empresa_id):
    columnas = m.ParametroLegal.__table__.columns
    datos = {c.name: 0.0 for c in columnas
             if not c.nullable and c.default is None and not c.primary_key}
    datos.update(empresa_id=empresa_id, periodo_key="01-2026", rmv=1130.0)
    return datos


def _fila(trabajador_id, monto):
    return {'_trabajador_id': trabajador_id, '_monto_grati': monto, '_aplica': True,
            '_concepto_key': rg.CONCEPTO_GRATI}


def test_registrar_dos_veces_reemplaza_y_no_duplica(db):
    assert rg.registrar_gratificaciones(db, 1, "12-2026", [_fila(10, 3000.0)], usuario="ana") == 1
    rg.registrar_gratificaciones(db, 1, "12-2026", [_fila(10, 3000.0)], usuario="ana")

    assert db.query(m.VariablesMes).count() == 1
    (h,) = rg.historial_gratificaciones(db, 1)
    assert (h['periodo_key'], h['monto'], h['usuario']) == ("12-2026", 3000.0, "ana")
    assert h['fecha'] and h['estado_planilla'] is None


def test_conserva_otros_conceptos_del_mes(db):
    db.add(m.VariablesMes(empresa_id=1, trabajador_id=10, periodo_key="12-2026",
                          conceptos_json=json.dumps({"BONO": 50.0})))
    db.commit()
    rg.registrar_gratificaciones(db, 1, "12-2026", [_fila(10, 3000.0)])
    cj = json.loads(db.query(m.VariablesMes).one().conceptos_json)
    assert cj["BONO"] == 50.0 and cj[rg.CONCEPTO_GRATI] == 3000.0


def test_rechaza_trabajador_de_otra_empresa_sin_guardar_nada(db):
    with pytest.raises(ValueError, match="otra empresa"):
        rg.registrar_gratificaciones(db, 2, "12-2026", [_fila(20, 100.0), _fila(10, 3000.0)])
    assert db.query(m.VariablesMes).count() == 0


def test_historial_ordena_por_fecha_e_incluye_registros_antiguos(db):
    for pk in ("12-2025", "07-2026"):
        db.add(m.VariablesMes(empresa_id=1, trabajador_id=10, periodo_key=pk,
                              conceptos_json=json.dumps({rg.CONCEPTO_GRATI: 1000.0})))
    db.commit()
    h = rg.historial_gratificaciones(db, 1)
    assert [x['periodo_key'] for x in h] == ["07-2026", "12-2025"]
    assert h[0]['fecha'] is None
    assert rg.historial_gratificaciones(db, 2) == []


def _app():
    from presentation.views import gratificaciones_cts
    gratificaciones_cts.render()


def test_pantalla_conserva_resultado_despues_de_registrar(db):
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_function(_app, default_timeout=60)
    at.session_state['empresa_activa_id'] = 1
    at.session_state['empresa_activa_nombre'] = "EMPRESA 1"
    at.session_state['usuario_logueado'] = "ana"
    at.run()
    at.button(key="btn_calc_grati").click().run()
    assert not at.exception
    at.button(key="btn_reg_grati").click().run()

    assert not at.exception
    assert at.session_state['_grati_filas']
    assert any("Ya registrada" in c.value for c in at.caption)
    assert any("Gratificaciones registradas para 1" in s.value for s in at.success)
    at.run()  # equivale al redibujado que provoca una descarga
    assert any("Ya registrada" in c.value for c in at.caption)
    assert any("Historial de Gratificaciones" in md.value for md in at.markdown)
    assert db.query(m.VariablesMes).count() == 1


def _app_limpiar():
    import streamlit as st
    from presentation.session_state import limpiar_resultados_beneficios
    limpiar_resultados_beneficios()
    st.write("ok")


def test_cambiar_de_empresa_borra_los_calculos_en_pantalla():
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_function(_app_limpiar)
    for k in ('_grati_filas', '_grati_mensaje', '_cts_filas', '_cts_envios', 'otra_cosa'):
        at.session_state[k] = 1
    at.run()
    assert not at.exception
    for k in ('_grati_filas', '_grati_mensaje', '_cts_filas', '_cts_envios'):
        assert k not in at.session_state
    assert 'otra_cosa' in at.session_state


def _fila_grati_completa(trabajador_id):
    return {
        'Trabajador': 'TRABAJADOR 1', 'DNI': '11111111', 'Sueldo Base': 3000.0, 'Asig. Fam.': 0.0,
        'Rem. Computables': 0.0, 'Base Computable': 3000.0, 'Factor': '100%', 'Meses': 6,
        'Gratificación': 3000.0, 'Bono Ext.': 270.0, 'TOTAL': 3270.0,
        '_trabajador_id': trabajador_id, '_monto_grati': 3000.0, '_aplica': True,
        '_concepto_key': rg.CONCEPTO_GRATI,
    }


def test_constancia_gratificacion_genera_una_pagina_por_trabajador(db):
    from presentation.views.gratificaciones_cts import generar_pdf_constancia_gratificacion
    import re

    db.add(m.Trabajador(id=11, empresa_id=1, num_doc="22222222", nombres="OTRO TRABAJADOR",
                        sueldo_base=2000.0, situacion="ACTIVO", tipo_contrato="PLANILLA"))
    db.commit()
    f2 = {**_fila_grati_completa(11), 'Trabajador': 'OTRO TRABAJADOR'}
    buf = generar_pdf_constancia_gratificacion(
        [_fila_grati_completa(10), f2], "EMPRESA 1", "20000000001", "", "",
        "Julio – Diciembre 2026", "12-2026", db)
    assert buf.getvalue().startswith(b"%PDF")
    assert len(re.findall(rb"/Type\s*/Page\b", buf.getvalue())) == 2


def test_cts_registrado_se_puede_cargar_sin_recalcular(db):
    from streamlit.testing.v1 import AppTest

    fila = {
        'Trabajador': 'TRABAJADOR 1', 'DNI': '11111111', 'Sueldo Base': 3000.0, 'Asig. Fam.': 0.0,
        'Rem. Computables': 0.0, 'Días no comp.': 0, 'Grati Ref.': 3000.0, 'Fuente': 'planilla',
        '1/6 Grati': 500.0, 'Base CTS': 3500.0, 'Factor': '100%', 'Meses': 6, 'Depósito CTS': 1750.0,
        'Período': 'MAY 2026 – OCT 2026', 'Observaciones': '',
        '_trabajador_id': 10, '_sueldo_usado': 3000.0, '_extras': 0.0, '_dias_no_comp': 0,
        '_dias_sueltos': 0, '_monto_cts': 1750.0, '_base_cts': 3500.0, '_sexto_grati': 500.0,
        '_meses': 6, '_factor': 1.0, '_aplica': True, '_grati_val': 3000.0,
        '_grati_fuente': 'planilla', '_regimen_trab': 'Régimen General', '_periodo_cts': 'MAY-OCT',
    }
    db.add(m.DepositoCTS(empresa_id=1, trabajador_id=10, periodo_label="MAY 2026 – OCT 2026",
                         periodo_key_deposito="11-2026", base_computable=3500.0, sexto_grati=500.0,
                         meses_computados=6, factor=1.0, monto=1750.0, estado="PENDIENTE",
                         detalle_json=json.dumps(fila)))
    db.commit()

    at = AppTest.from_function(_app, default_timeout=60)
    at.session_state['empresa_activa_id'] = 1
    at.session_state['empresa_activa_nombre'] = "EMPRESA 1"
    at.run()
    assert not at.exception
    assert not at.session_state['_cts_filas'] if '_cts_filas' in at.session_state else True
    assert any("Historial de Depósitos CTS" in md.value for md in at.markdown)  # visible sin calcular

    at.button(key="btn_cargar_cts_1").click().run()
    assert not at.exception
    assert at.session_state['_cts_filas'][0]['_monto_cts'] == 1750.0
    assert any("depósitos registrados" in c.value for c in at.caption)


def test_nombre_en_pdf_no_repite_apellidos():
    from types import SimpleNamespace as T
    from presentation.views.gratificaciones_cts import _nombre_para_documento as n

    # `nombres` ya trae el nombre completo: los apellidos no se repiten
    assert n(T(nombres="SALAS RIVERA ROXANA LORENA", apellido_paterno="SALAS",
               apellido_materno="RIVERA")) == "SALAS RIVERA, ROXANA LORENA"
    # registro antiguo: `nombres` solo tenía los nombres
    assert n(T(nombres="ROXANA LORENA", apellido_paterno="SALAS",
               apellido_materno="RIVERA")) == "SALAS RIVERA, ROXANA LORENA"
    # apellidos al final o sin apellidos separados: se deja tal cual
    assert n(T(nombres="ROXANA SALAS RIVERA", apellido_paterno="SALAS",
               apellido_materno="RIVERA")) == "ROXANA SALAS RIVERA"
    assert n(T(nombres="JUAN PEREZ", apellido_paterno=None, apellido_materno=None)) == "JUAN PEREZ"


def test_confirmar_pago_valida_bloquea_cambios_y_se_puede_anular(db):
    rg.registrar_gratificaciones(db, 1, "12-2026", [_fila(10, 3000.0)])
    fecha = datetime.date(2026, 12, 15)

    with pytest.raises(ValueError, match="no superar"):
        rg.confirmar_pago(db, 1, "12-2026", {10: 5000.0}, fecha)
    assert rg.confirmar_pago(db, 1, "12-2026", {10: 3270.0}, fecha, "ana") == 1

    (h,) = rg.historial_gratificaciones(db, 1)
    assert (h['total'], h['pago_monto'], h['pago_fecha']) == (3270.0, 3270.0, "15/12/2026")
    with pytest.raises(ValueError, match="pago confirmado"):
        rg.registrar_gratificaciones(db, 1, "12-2026", [_fila(10, 2000.0)])

    assert rg.anular_pago(db, 1, "12-2026") == 1
    assert rg.historial_gratificaciones(db, 1)[0]['pago_monto'] == 0.0

    db.add(m.PlanillaMensual(empresa_id=1, periodo_key="12-2026", estado="CERRADA",
                             resultado_json="[]", auditoria_json="{}"))
    db.commit()
    with pytest.raises(ValueError, match="CERRADA"):
        rg.confirmar_pago(db, 1, "12-2026", {10: 3270.0}, fecha)


def test_tesoreria_no_cuenta_la_grati_pagada_como_prestamo():
    from core.use_cases.generador_reportes_calculo import _bucket_descuentos_tesoreria
    from core.use_cases.generador_asiento_contable import _es_descuento_ya_manejado

    clave = f"{rg.PREFIJO_DSCTO_PAGADA} el 15/12/2026"
    assert sum(_bucket_descuentos_tesoreria({clave: 3270.0}).values()) == 0
    assert _es_descuento_ya_manejado(clave)


def _app_planilla():
    from presentation.views import calculo_mensual
    calculo_mensual._render_planilla_tab(1, "EMPRESA 1", "12 - Diciembre", 2026, "12-2026", 12)


def test_planilla_descuenta_la_grati_ya_depositada(db):
    from streamlit.testing.v1 import AppTest

    p = _parametros(1)
    ceros = {c.name: 0.0 for c in m.ParametroLegal.__table__.columns
             if c.type.python_type is float and c.default is None}
    p = {**ceros, **p}
    p.update(periodo_key="12-2026", uit=5500.0, tasa_essalud=9.0, tasa_onp=13.0, tasa_eps=6.75)
    db.add(m.ParametroLegal(**p))
    db.add(m.Concepto(empresa_id=1, nombre=rg.CONCEPTO_GRATI, tipo="INGRESO"))
    db.commit()
    rg.registrar_gratificaciones(db, 1, "12-2026", [_fila(10, 3000.0)])

    def _calcular():
        at = AppTest.from_function(_app_planilla, default_timeout=60)
        at.session_state['empresa_activa_regimen'] = "Régimen General"
        at.run()
        next(b for b in at.button if "Ejecutar Motor" in b.label).click().run()
        assert not at.exception, at.exception
        return at.session_state['res_planilla'], at.session_state['auditoria_data']['11111111']

    antes, _ = _calcular()
    assert "Grati Pagada" not in antes.columns

    rg.confirmar_pago(db, 1, "12-2026", {10: 3270.0}, datetime.date(2026, 12, 15))
    despues, aud = _calcular()

    assert despues.iloc[0]["Grati Pagada"] == 3270.0
    assert despues.iloc[0]["TOTAL BRUTO"] == antes.iloc[0]["TOTAL BRUTO"]
    assert despues.iloc[0]["NETO A PAGAR"] == pytest.approx(antes.iloc[0]["NETO A PAGAR"] - 3270.0)
    assert aud["ingresos"]["Gratificación"] == 3000.0
    assert aud["descuentos"]["Gratificación pagada el 15/12/2026"] == 3270.0
