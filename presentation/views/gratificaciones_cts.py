"""
Módulo de Gratificaciones y CTS.

Gratificaciones: Ley 27735 — dos pagos anuales (Julio y Diciembre).
CTS: D.L. 650 — dos depósitos anuales (Mayo y Noviembre).
"""
import io
import json
import calendar
import datetime

import pandas as pd
import streamlit as st
from reportlab.lib import colors
from reportlab.lib.pagesizes import landscape, A4
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, PageBreak
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_CENTER, TA_RIGHT, TA_LEFT

from infrastructure.database.connection import SessionLocal
from infrastructure.database.models import (
    Trabajador, VariablesMes, DepositoCTS, Empresa,
)
from core.use_cases.calculo_beneficios_sociales import (
    calcular_gratificacion_trabajador,
    calcular_cts_trabajador,
    SEMESTRES_GRATI,
    PERIODOS_CTS,
    rango_cts,
    rango_grati,
    periodo_keys_rango,
    meses_con_servicio,
    dias_no_computables_cts,
    extras_computables_cts,
    extras_computables_regulares,
    OPCIONES_GRATI_VOLUNTARIA,
)
from core.use_cases.registro_gratificacion import (
    registrar_gratificaciones,
    historial_gratificaciones,
    confirmar_pago,
    anular_pago,
)
from infrastructure.repositories.repo_beneficios import (
    cargar_parametro_vigente,
    cargar_variables_rango,
    nombres_conceptos_computables_cts,
    nombres_conceptos_computables_grati,
    planilla_cerrada,
    sueldos_de_planilla,
)


def _anios_selector(hoy: datetime.date) -> list:
    return list(range(hoy.year - 2, hoy.year + 2))


def _periodo_cts_sugerido(hoy: datetime.date) -> tuple:
    """Depósito CTS que toca procesar a la fecha: de diciembre a mayo el de mayo
    (NOV-ABR), de junio a noviembre el de noviembre (MAY-OCT)."""
    if 6 <= hoy.month <= 11:
        return 'MAY-OCT', hoy.year
    return 'NOV-ABR', (hoy.year + 1 if hoy.month == 12 else hoy.year)

C_NAVY  = colors.HexColor("#0F2744")
C_STEEL = colors.HexColor("#1E4D8C")
C_LIGHT = colors.HexColor("#F0F4F9")
C_GRAY  = colors.HexColor("#64748B")
C_WHITE = colors.white


def _nombre_para_documento(t) -> str:
    """«APELLIDOS, NOMBRES» para los PDF. El campo `nombres` del Maestro de Personal ya
    guarda el nombre completo (apellidos + nombres), así que NO se le vuelven a anteponer
    los apellidos: solo se separan con una coma."""
    completo = (t.nombres or '').strip()
    apellidos = " ".join(p for p in [(getattr(t, 'apellido_paterno', '') or '').strip(),
                                     (getattr(t, 'apellido_materno', '') or '').strip()] if p)
    if not apellidos:
        return completo
    if completo.upper().startswith(apellidos.upper()):
        solo_nombres = completo[len(apellidos):].strip()
        return f"{apellidos}, {solo_nombres}" if solo_nombres else apellidos
    if apellidos.upper() in completo.upper():
        return completo  # los apellidos ya van dentro del nombre; no se repiten
    return f"{apellidos}, {completo}"  # registro antiguo: `nombres` tenía solo los nombres


# ── Helpers período grati ↔ período CTS ────────────────────────────────────────

def _grati_periodo_key(periodo_cts: str, anio_dep: int) -> str:
    """Retorna el periodo_key de la grati que sirve como referencia para este depósito CTS."""
    # NOV-ABR (depósito Mayo) → grati Diciembre año anterior
    # MAY-OCT (depósito Nov)  → grati Julio año mismo
    return f"12-{anio_dep - 1}" if periodo_cts == 'NOV-ABR' else f"07-{anio_dep}"


def _semestre_grati(periodo_cts: str) -> str:
    return 'JUL-DIC' if periodo_cts == 'NOV-ABR' else 'ENE-JUN'


def _anio_grati(periodo_cts: str, anio_dep: int) -> int:
    return anio_dep - 1 if periodo_cts == 'NOV-ABR' else anio_dep


# ── Helpers de exportación ─────────────────────────────────────────────────────

def _excel_beneficios(df: pd.DataFrame, titulo: str) -> io.BytesIO:
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine='openpyxl') as writer:
        df.to_excel(writer, index=False, startrow=3, sheet_name='Detalle')
        ws = writer.sheets['Detalle']
        ws['A1'] = titulo
        ws['A2'] = f"Generado: {datetime.date.today().strftime('%d/%m/%Y')}"
    buf.seek(0)
    return buf


def _pdf_beneficios(df: pd.DataFrame, titulo: str, empresa_nombre: str) -> io.BytesIO:
    """PDF genérico para Gratificaciones (landscape letter, columnas simples)."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4),
                            leftMargin=30, rightMargin=30, topMargin=30, bottomMargin=30)
    st_h   = ParagraphStyle('H', fontName='Helvetica-Bold', fontSize=11, textColor=C_NAVY)
    st_sub = ParagraphStyle('S', fontName='Helvetica', fontSize=8)
    st_hdr = ParagraphStyle('Hdr', fontName='Helvetica-Bold', fontSize=7,
                             textColor=C_WHITE, leading=9)
    st_cel = ParagraphStyle('Cel', fontName='Helvetica', fontSize=7, leading=9)

    elems = [
        Paragraph(empresa_nombre.upper(), st_h),
        Paragraph(titulo, st_h),
        Paragraph(f"Fecha: {datetime.date.today().strftime('%d/%m/%Y')}", st_sub),
        Spacer(1, 10),
    ]

    W = 842 - 60  # landscape A4 usable
    # Primer col más ancho para nombre, resto proporcional
    n_cols = len(df.columns)
    rest_w = (W - 150) / max(n_cols - 1, 1)
    col_widths = [150] + [rest_w] * (n_cols - 1)

    header_row = [Paragraph(str(c), st_hdr) for c in df.columns]
    data_rows  = [[Paragraph(str(v) if pd.notna(v) else '', st_cel) for v in row]
                  for _, row in df.iterrows()]

    tbl = Table([header_row] + data_rows, colWidths=col_widths, repeatRows=1)
    tbl.setStyle(TableStyle([
        ('BACKGROUND',     (0, 0), (-1, 0), C_NAVY),
        ('FONTSIZE',       (0, 0), (-1, -1), 7),
        ('GRID',           (0, 0), (-1, -1), 0.4, colors.grey),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [C_WHITE, C_LIGHT]),
        ('VALIGN',         (0, 0), (-1, -1), 'TOP'),
        ('LEFTPADDING',    (0, 0), (-1, -1), 3),
        ('RIGHTPADDING',   (0, 0), (-1, -1), 3),
    ]))
    elems.append(tbl)
    doc.build(elems)
    buf.seek(0)
    return buf


def _pdf_declaracion_cts(filas: list, titulo: str,
                          empresa_nombre: str, empresa_ruc: str = '',
                          empresa_domicilio: str = '', periodo_label: str = '') -> io.BytesIO:
    """PDF de declaración CTS: A4 horizontal, encabezado corporativo y columnas que
    caben en la hoja. `filas` son las filas calculadas en pantalla (incluye claves '_')."""
    buf = io.BytesIO()
    PAGE_W, PAGE_H = landscape(A4)  # 842 × 595
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4),
                            leftMargin=30, rightMargin=30, topMargin=30, bottomMargin=30)
    W = PAGE_W - 60  # ≈ 782pt

    st_emp = ParagraphStyle('Emp', fontName='Helvetica-Bold', fontSize=13,
                             textColor=C_WHITE, leading=16)
    st_sub_hdr = ParagraphStyle('SubH', fontName='Helvetica', fontSize=8,
                                 textColor=C_GRAY, leading=11)
    st_tit = ParagraphStyle('Tit', fontName='Helvetica-Bold', fontSize=11,
                             textColor=C_NAVY, alignment=TA_CENTER, spaceAfter=4)
    st_fecha = ParagraphStyle('Fec', fontName='Helvetica', fontSize=8,
                               textColor=C_GRAY, alignment=TA_CENTER)
    st_hdr  = ParagraphStyle('Hdr', fontName='Helvetica-Bold', fontSize=7,
                              textColor=C_WHITE, leading=9)
    st_cel  = ParagraphStyle('Cel', fontName='Helvetica', fontSize=7, leading=9)

    # Header corporativo
    sub_parts = [p for p in [f"RUC: {empresa_ruc}" if empresa_ruc else '',
                              empresa_domicilio] if p]
    hdr_data = [[Paragraph(empresa_nombre.upper(), st_emp)],
                [Paragraph("  |  ".join(sub_parts), st_sub_hdr)]]
    t_hdr = Table(hdr_data, colWidths=[W])
    t_hdr.setStyle(TableStyle([
        ('BACKGROUND',    (0, 0), (-1, -1), C_NAVY),
        ('LEFTPADDING',   (0, 0), (-1, -1), 10),
        ('TOPPADDING',    (0, 0), (0, 0),   8),
        ('BOTTOMPADDING', (0, 1), (-1, -1), 8),
        ('TOPPADDING',    (0, 1), (-1, -1), 2),
    ]))

    elems = [
        t_hdr, Spacer(1, 6),
        Paragraph(titulo, st_tit),
        Paragraph((f"Periodo computable: {periodo_label}  ·  " if periodo_label else "")
                  + f"Generado: {datetime.date.today().strftime('%d/%m/%Y')}", st_fecha),
        Spacer(1, 8),
    ]

    # Columnas fijas de la declaración (suma = W = 782 pt). El periodo va en el
    # subtítulo y la fuente del sueldo/gratificación no se imprime: son datos de
    # trabajo en pantalla, no parte de la constancia.
    def _m(v):
        try:
            return f"{float(v):,.2f}"
        except (TypeError, ValueError):
            return ""

    columnas = [
        ("Trabajador",               170, lambda f: f.get('Trabajador', ''),                   TA_LEFT),
        ("DNI",                       55, lambda f: f.get('DNI', ''),                          TA_LEFT),
        ("Sueldo",                    55, lambda f: _m(f.get('Sueldo Base')),                  TA_RIGHT),
        ("Asig. Fam.",                45, lambda f: _m(f.get('Asig. Fam.')),                   TA_RIGHT),
        ("Rem. Comput.",              55, lambda f: _m(f.get('Rem. Computables')),             TA_RIGHT),
        ("1/6 Grati",                 50, lambda f: _m(f.get('1/6 Grati')),                    TA_RIGHT),
        ("Base CTS",                  58, lambda f: _m(f.get('Base CTS')),                     TA_RIGHT),
        ("Tiempo",                    60, lambda f: f"{f.get('_meses', f.get('Meses', 0))} m"
                                                    + (f" {f.get('_dias_sueltos')} d" if f.get('_dias_sueltos') else ""), TA_CENTER),
        ("Días no comp.",             45, lambda f: str(f.get('Días no comp.', 0) or 0),       TA_CENTER),
        ("Factor",                    35, lambda f: f.get('Factor', ''),                       TA_CENTER),
        ("Depósito S/",               64, lambda f: _m(f.get('Depósito CTS')),                 TA_RIGHT),
        ("Observaciones",             90, lambda f: f.get('Observaciones', '') or '',          TA_LEFT),
    ]
    col_widths = [c[1] for c in columnas]
    estilos = {al: ParagraphStyle(f'Cel{al}', parent=st_cel, alignment=al)
               for al in (TA_LEFT, TA_RIGHT, TA_CENTER)}

    header_row = [Paragraph(c[0], st_hdr) for c in columnas]
    data_rows = [[Paragraph(str(c[2](f)), estilos[c[3]]) for c in columnas] for f in filas]

    total_dep = sum(float(f.get('Depósito CTS', 0) or 0) for f in filas)
    st_tot = ParagraphStyle('Tot', fontName='Helvetica-Bold', fontSize=7,
                             textColor=C_NAVY, alignment=TA_RIGHT)
    tot_row = [Paragraph('', st_tot) for _ in columnas]
    tot_row[0] = Paragraph(f'TOTAL ({len(filas)} trabajadores)',
                           ParagraphStyle('TotL', parent=st_tot, alignment=TA_LEFT))
    idx_dep = [c[0] for c in columnas].index("Depósito S/")
    tot_row[idx_dep] = Paragraph(f"{total_dep:,.2f}", st_tot)

    tbl = Table([header_row] + data_rows + [tot_row], colWidths=col_widths, repeatRows=1)
    tbl.setStyle(TableStyle([
        ('BACKGROUND',     (0, 0), (-1, 0), C_NAVY),
        ('FONTSIZE',       (0, 0), (-1, -1), 7),
        ('GRID',           (0, 0), (-1, -1), 0.4, colors.grey),
        ('ROWBACKGROUNDS', (0, 1), (-1, -2), [C_WHITE, C_LIGHT]),
        ('BACKGROUND',     (0, -1), (-1, -1), colors.HexColor("#D6E4F7")),
        ('VALIGN',         (0, 0), (-1, -1), 'MIDDLE'),
        ('LEFTPADDING',    (0, 0), (-1, -1), 3),
        ('RIGHTPADDING',   (0, 0), (-1, -1), 3),
    ]))
    elems.append(tbl)

    doc.build(elems)
    buf.seek(0)
    return buf


def generar_pdf_liquidacion_cts_individual(
    filas: list,
    empresa_nombre: str,
    empresa_ruc: str,
    empresa_domicilio: str,
    empresa_rep: str,
    periodo_label: str,
    periodo_key_dep: str,
    db_session,
) -> io.BytesIO:
    """
    PDF multi-página: una hoja de liquidación CTS por trabajador (D.S. 004-97-TR).
    Estilo corporativo idéntico al de boletas de pago.
    """
    buf = io.BytesIO()
    PAGE_W, PAGE_H = A4  # 595 × 842
    doc = SimpleDocTemplate(buf, pagesize=A4,
                            leftMargin=36, rightMargin=36, topMargin=36, bottomMargin=36)
    W = PAGE_W - 72  # ≈ 523pt

    # ── Estilos ────────────────────────────────────────────────────────────────
    st_emp  = ParagraphStyle('Emp',  fontName='Helvetica-Bold', fontSize=15,
                              textColor=C_WHITE, leading=18)
    st_sub  = ParagraphStyle('Sub',  fontName='Helvetica',      fontSize=8,
                              textColor=C_GRAY,  leading=11)
    st_tit  = ParagraphStyle('Tit',  fontName='Helvetica-Bold', fontSize=12,
                              textColor=C_NAVY,  alignment=TA_CENTER, spaceAfter=2)
    st_per  = ParagraphStyle('Per',  fontName='Helvetica',      fontSize=10,
                              textColor=C_STEEL, alignment=TA_CENTER, spaceAfter=0)
    st_lbl  = ParagraphStyle('Lbl',  fontName='Helvetica-Bold', fontSize=8,
                              textColor=C_WHITE, leading=11)
    st_val  = ParagraphStyle('Val',  fontName='Helvetica',      fontSize=8,
                              textColor=C_NAVY,  leading=11)
    st_row  = ParagraphStyle('Row',  fontName='Helvetica',      fontSize=8,
                              textColor=C_NAVY,  leading=11)
    st_bold = ParagraphStyle('Bold', fontName='Helvetica-Bold', fontSize=9,
                              textColor=C_NAVY,  leading=12)
    st_mto  = ParagraphStyle('Mto',  fontName='Helvetica-Bold', fontSize=10,
                              textColor=C_STEEL, leading=13, alignment=TA_RIGHT)
    st_foot = ParagraphStyle('Foot', fontName='Helvetica',      fontSize=7,
                              textColor=C_GRAY,  leading=10)

    # ── Mes de depósito legible ────────────────────────────────────────────────
    _meses_es = {1:'Enero',2:'Febrero',3:'Marzo',4:'Abril',5:'Mayo',6:'Junio',
                 7:'Julio',8:'Agosto',9:'Septiembre',10:'Octubre',
                 11:'Noviembre',12:'Diciembre'}
    try:
        _mes_num, _anio_num = int(periodo_key_dep[:2]), int(periodo_key_dep[3:])
        fecha_limite_str = f"15 de {_meses_es.get(_mes_num,'?')} de {_anio_num}"
    except Exception:
        fecha_limite_str = periodo_key_dep

    all_elements = []

    for i, f in enumerate(filas):
        if not f.get('_aplica') or f.get('_monto_cts', 0) <= 0:
            continue

        t_id = f['_trabajador_id']
        t = db_session.query(Trabajador).get(t_id)
        if not t:
            continue

        # Datos trabajador
        nombre_completo = _nombre_para_documento(t)
        tipo_doc_label = {'01': 'DNI', '04': 'CE'}.get(
            getattr(t, 'tipo_documento', '01') or '01', 'Doc.')
        fecha_ing_str = (t.fecha_ingreso.strftime('%d/%m/%Y')
                         if t.fecha_ingreso else '—')
        cargo_str    = getattr(t, 'cargo', '') or '—'
        regimen_str  = f.get('_regimen_trab', '') or '—'
        pension_str  = getattr(t, 'sistema_pension', '') or '—'

        # Banco/cuenta CTS desde DepositoCTS más reciente
        dep_banco = '—'
        dep_cuenta = '—'
        try:
            dep_rec = (
                db_session.query(DepositoCTS)
                .filter_by(empresa_id=t.empresa_id, trabajador_id=t_id)
                .order_by(DepositoCTS.fecha_registro.desc())
                .first()
            )
            if dep_rec:
                dep_banco  = dep_rec.banco_cts  or '—'
                dep_cuenta = dep_rec.cuenta_cts or '—'
        except Exception:
            pass

        elems = []

        # ── A. Header corporativo ──────────────────────────────────────────────
        sub_parts = [p for p in [
            f"RUC: {empresa_ruc}" if empresa_ruc else '',
            empresa_domicilio,
            f"Rep. Legal: {empresa_rep}" if empresa_rep else '',
        ] if p]
        hdr_data = [[Paragraph(empresa_nombre.upper(), st_emp)],
                    [Paragraph("  |  ".join(sub_parts), st_sub)]]
        t_hdr = Table(hdr_data, colWidths=[W])
        t_hdr.setStyle(TableStyle([
            ('BACKGROUND',    (0, 0), (-1, -1), C_NAVY),
            ('LEFTPADDING',   (0, 0), (-1, -1), 10),
            ('TOPPADDING',    (0, 0), (0, 0),   8),
            ('BOTTOMPADDING', (0, 1), (-1, -1), 8),
            ('TOPPADDING',    (0, 1), (-1, -1), 2),
        ]))
        elems += [Spacer(1, 4), t_hdr, Spacer(1, 6)]

        # ── B. Título ──────────────────────────────────────────────────────────
        elems += [
            Paragraph("HOJA DE LIQUIDACIÓN DE CTS", st_tit),
            Paragraph(
                f"Período: {periodo_label}  —  Fecha límite de depósito: {fecha_limite_str}",
                st_per,
            ),
            Spacer(1, 8),
        ]

        # ── C. Datos del trabajador ────────────────────────────────────────────
        W2 = W / 2
        W_lbl = 120
        W_val = W2 - W_lbl
        trab_data = [
            [Paragraph('Apellidos y Nombres', st_lbl),
             Paragraph(nombre_completo, st_val),
             Paragraph(tipo_doc_label, st_lbl),
             Paragraph(t.num_doc, st_val)],
            [Paragraph('Cargo', st_lbl),
             Paragraph(cargo_str, st_val),
             Paragraph('Fecha de Ingreso', st_lbl),
             Paragraph(fecha_ing_str, st_val)],
            [Paragraph('Régimen Laboral', st_lbl),
             Paragraph(regimen_str, st_val),
             Paragraph('Sistema Pensionario', st_lbl),
             Paragraph(pension_str, st_val)],
        ]
        t_trab = Table(trab_data, colWidths=[W_lbl, W_val, W_lbl, W_val])
        t_trab.setStyle(TableStyle([
            ('BACKGROUND',  (0, 0), (0, -1), C_NAVY),
            ('BACKGROUND',  (2, 0), (2, -1), C_NAVY),
            ('BACKGROUND',  (1, 0), (1, -1), C_LIGHT),
            ('BACKGROUND',  (3, 0), (3, -1), C_LIGHT),
            ('GRID',        (0, 0), (-1, -1), 0.8, C_STEEL),
            ('FONTSIZE',    (0, 0), (-1, -1), 8),
            ('LEFTPADDING', (0, 0), (-1, -1), 6),
            ('TOPPADDING',  (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING',(0,0), (-1, -1), 4),
            ('VALIGN',      (0, 0), (-1, -1), 'MIDDLE'),
        ]))
        elems += [t_trab, Spacer(1, 10)]

        # ── D. Desglose CTS ────────────────────────────────────────────────────
        grati_ref_val  = f.get('_grati_val', 0.0)
        sexto_grati    = f.get('_sexto_grati', 0.0)
        base_cts       = f.get('_base_cts', 0.0)
        meses_comp     = f.get('_meses', 0)
        factor_cts     = f.get('_factor', 0.0)
        monto_cts      = f.get('_monto_cts', 0.0)
        periodo_lab    = f.get('Período', '')

        W_lbl2 = 310
        W_val2 = W - W_lbl2

        def _fila(label, valor, bold=False, fondo=None):
            _s_l = st_bold if bold else st_row
            _s_v = ParagraphStyle('v', fontName='Helvetica-Bold' if bold else 'Helvetica',
                                   fontSize=9 if bold else 8,
                                   textColor=C_NAVY, alignment=TA_RIGHT, leading=12)
            return [Paragraph(label, _s_l), Paragraph(str(valor), _s_v)]

        # Sueldo efectivamente usado en el cálculo (vigente al cierre), no el actual del maestro
        sueldo_base = f.get('_sueldo_usado', t.sueldo_base or 0.0)
        extras_cts  = f.get('_extras', 0.0) or 0.0
        dias_nc     = f.get('_dias_no_comp', 0) or 0
        rmv_asig    = f.get('Asig. Fam.', 0.0)
        if not isinstance(rmv_asig, (int, float)):
            try:
                rmv_asig = float(rmv_asig)
            except Exception:
                rmv_asig = 0.0

        desglose_data = [
            _fila('Remuneración básica mensual', f"S/  {sueldo_base:,.2f}"),
            _fila('Asignación familiar', f"S/  {rmv_asig:,.2f}"),
        ]
        if extras_cts:
            desglose_data.append(_fila('Remuneraciones computables (promedio)', f"S/  {extras_cts:,.2f}"))
        desglose_data += [
            _fila(f'Gratificación de referencia ({_semestre_grati(_get_periodo_cts_from_filas(f))} {_anio_grati(_get_periodo_cts_from_filas(f), _anio_from_periodo_key(periodo_key_dep))})',
                  f"S/  {grati_ref_val:,.2f}"),
            _fila('  → 1/6 de gratificación (base CTS)', f"S/  {sexto_grati:,.2f}"),
            _fila('BASE COMPUTABLE', f"S/  {base_cts:,.2f}", bold=True),
            _fila('Período computable', periodo_lab),
            _fila('Meses computados', str(meses_comp)
                  + (f" y {f.get('_dias_sueltos', 0)} día(s)" if f.get('_dias_sueltos') else "")),
        ]
        if dias_nc:
            desglose_data.append(_fila('Días no computables descontados (faltas/suspensiones)', str(dias_nc)))
        desglose_data += [
            _fila(f'Factor ({regimen_str})', f"{factor_cts*100:.0f}%"),
            _fila('MONTO A DEPOSITAR', f"S/  {monto_cts:,.2f}", bold=True),
        ]
        _idx_destacados = [i for i, (lbl, _) in enumerate(desglose_data)
                           if lbl.text in ('BASE COMPUTABLE', 'MONTO A DEPOSITAR')]

        t_des = Table(desglose_data, colWidths=[W_lbl2, W_val2])
        row_styles = []
        for idx, (_, v) in enumerate(desglose_data):
            bg = C_LIGHT if idx % 2 == 0 else C_WHITE
            row_styles.append(('BACKGROUND', (0, idx), (-1, idx), bg))
        # Fila base computable y monto a depositar en C_LIGHT con borde
        for idx in _idx_destacados:
            row_styles.append(('BACKGROUND', (0, idx), (-1, idx), colors.HexColor("#D6E4F7")))
            row_styles.append(('LINEABOVE',  (0, idx), (-1, idx), 0.8, C_STEEL))
            row_styles.append(('LINEBELOW',  (0, idx), (-1, idx), 0.8, C_STEEL))

        t_des.setStyle(TableStyle([
            ('GRID',         (0, 0), (-1, -1), 0.3, colors.HexColor("#CBD5E1")),
            ('FONTSIZE',     (0, 0), (-1, -1), 8),
            ('LEFTPADDING',  (0, 0), (-1, -1), 8),
            ('RIGHTPADDING', (0, 0), (-1, -1), 8),
            ('TOPPADDING',   (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING',(0, 0), (-1, -1), 4),
            ('VALIGN',       (0, 0), (-1, -1), 'MIDDLE'),
        ] + row_styles))
        elems += [t_des, Spacer(1, 10)]

        # ── E. Datos bancarios ─────────────────────────────────────────────────
        banco_data = [[
            Paragraph('Entidad Financiera', st_lbl),
            Paragraph(dep_banco, st_val),
            Paragraph('N° Cuenta CTS', st_lbl),
            Paragraph(dep_cuenta, st_val),
        ]]
        t_banco = Table(banco_data, colWidths=[W_lbl, W_val, W_lbl, W_val])
        t_banco.setStyle(TableStyle([
            ('BACKGROUND',   (0, 0), (0, -1), C_NAVY),
            ('BACKGROUND',   (2, 0), (2, -1), C_NAVY),
            ('BACKGROUND',   (1, 0), (1, -1), C_LIGHT),
            ('BACKGROUND',   (3, 0), (3, -1), C_LIGHT),
            ('GRID',         (0, 0), (-1, -1), 0.8, C_STEEL),
            ('FONTSIZE',     (0, 0), (-1, -1), 8),
            ('LEFTPADDING',  (0, 0), (-1, -1), 6),
            ('TOPPADDING',   (0, 0), (-1, -1), 5),
            ('BOTTOMPADDING',(0, 0), (-1, -1), 5),
            ('VALIGN',       (0, 0), (-1, -1), 'MIDDLE'),
        ]))
        elems += [t_banco, Spacer(1, 24)]

        # ── F. Footer firmas ───────────────────────────────────────────────────
        firma_data = [[
            Paragraph(
                f"Generado: {datetime.date.today().strftime('%d/%m/%Y')}",
                st_foot,
            ),
            Paragraph(
                "___________________________<br/>Firma y Sello del Empleador",
                ParagraphStyle('FirmE', fontName='Helvetica', fontSize=7,
                                textColor=C_GRAY, alignment=TA_RIGHT, leading=10),
            ),
        ]]
        t_firma = Table(firma_data, colWidths=[W * 0.5, W * 0.5])
        t_firma.setStyle(TableStyle([
            ('VALIGN',  (0, 0), (-1, -1), 'BOTTOM'),
            ('TOPPADDING', (0, 0), (-1, -1), 0),
        ]))
        elems.append(t_firma)

        all_elements += elems
        # PageBreak entre trabajadores (no al final)
        all_elements.append(PageBreak())

    # Eliminar último PageBreak
    if all_elements and isinstance(all_elements[-1], PageBreak):
        all_elements.pop()

    if not all_elements:
        # PDF vacío con mensaje
        all_elements = [Paragraph("No hay liquidaciones CTS para mostrar.",
                                   ParagraphStyle('msg', fontName='Helvetica', fontSize=10))]

    doc.build(all_elements)
    buf.seek(0)
    return buf


def generar_pdf_constancia_gratificacion(
    filas: list,
    empresa_nombre: str,
    empresa_ruc: str,
    empresa_domicilio: str,
    empresa_rep: str,
    semestre_label: str,
    periodo_pago: str,
    db_session,
) -> io.BytesIO:
    """
    PDF multi-página: una constancia informativa de gratificación legal por trabajador.
    No reemplaza la boleta de pago, donde la gratificación figura como ingreso del mes.
    """
    buf = io.BytesIO()
    PAGE_W, PAGE_H = A4
    doc = SimpleDocTemplate(buf, pagesize=A4,
                            leftMargin=36, rightMargin=36, topMargin=36, bottomMargin=36)
    W = PAGE_W - 72

    st_emp  = ParagraphStyle('Emp',  fontName='Helvetica-Bold', fontSize=15, textColor=C_WHITE, leading=18)
    st_sub  = ParagraphStyle('Sub',  fontName='Helvetica',      fontSize=8,  textColor=C_GRAY,  leading=11)
    st_tit  = ParagraphStyle('Tit',  fontName='Helvetica-Bold', fontSize=12, textColor=C_NAVY,
                              alignment=TA_CENTER, spaceAfter=2)
    st_per  = ParagraphStyle('Per',  fontName='Helvetica',      fontSize=10, textColor=C_STEEL,
                              alignment=TA_CENTER)
    st_lbl  = ParagraphStyle('Lbl',  fontName='Helvetica-Bold', fontSize=8,  textColor=C_WHITE, leading=11)
    st_val  = ParagraphStyle('Val',  fontName='Helvetica',      fontSize=8,  textColor=C_NAVY,  leading=11)
    st_row  = ParagraphStyle('Row',  fontName='Helvetica',      fontSize=8,  textColor=C_NAVY,  leading=11)
    st_bold = ParagraphStyle('Bold', fontName='Helvetica-Bold', fontSize=9,  textColor=C_NAVY,  leading=12)
    st_foot = ParagraphStyle('Foot', fontName='Helvetica',      fontSize=7,  textColor=C_GRAY,  leading=10)

    mes_pago = int(periodo_pago[:2])
    fecha_limite = f"15 de {'Julio' if mes_pago == 7 else 'Diciembre'} de {periodo_pago[3:]}"

    def _m(v):
        try:
            return f"S/  {float(v):,.2f}"
        except (TypeError, ValueError):
            return "S/  0.00"

    def _fila(label, valor, bold=False):
        s_v = ParagraphStyle('v', fontName='Helvetica-Bold' if bold else 'Helvetica',
                             fontSize=9 if bold else 8, textColor=C_NAVY, alignment=TA_RIGHT, leading=12)
        return [Paragraph(label, st_bold if bold else st_row), Paragraph(str(valor), s_v)]

    elementos = []
    for f in filas:
        if not f.get('_aplica') or (f.get('_monto_grati') or 0) <= 0:
            continue
        t = db_session.query(Trabajador).get(f['_trabajador_id'])
        if not t:
            continue
        nombre = _nombre_para_documento(t)
        tipo_doc = {'01': 'DNI', '04': 'CE'}.get(getattr(t, 'tipo_documento', '01') or '01', 'Doc.')

        sub = [p for p in [f"RUC: {empresa_ruc}" if empresa_ruc else '', empresa_domicilio,
                           f"Rep. Legal: {empresa_rep}" if empresa_rep else ''] if p]
        t_hdr = Table([[Paragraph(empresa_nombre.upper(), st_emp)],
                       [Paragraph("  |  ".join(sub), st_sub)]], colWidths=[W])
        t_hdr.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), C_NAVY), ('LEFTPADDING', (0, 0), (-1, -1), 10),
            ('TOPPADDING', (0, 0), (0, 0), 8), ('BOTTOMPADDING', (0, 1), (-1, -1), 8),
            ('TOPPADDING', (0, 1), (-1, -1), 2),
        ]))

        W_lbl = 120
        W_val = W / 2 - W_lbl
        t_trab = Table([
            [Paragraph('Apellidos y Nombres', st_lbl), Paragraph(nombre, st_val),
             Paragraph(tipo_doc, st_lbl), Paragraph(t.num_doc, st_val)],
            [Paragraph('Cargo', st_lbl), Paragraph(getattr(t, 'cargo', '') or '—', st_val),
             Paragraph('Fecha de Ingreso', st_lbl),
             Paragraph(t.fecha_ingreso.strftime('%d/%m/%Y') if t.fecha_ingreso else '—', st_val)],
        ], colWidths=[W_lbl, W_val, W_lbl, W_val])
        t_trab.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (0, -1), C_NAVY), ('BACKGROUND', (2, 0), (2, -1), C_NAVY),
            ('BACKGROUND', (1, 0), (1, -1), C_LIGHT), ('BACKGROUND', (3, 0), (3, -1), C_LIGHT),
            ('GRID', (0, 0), (-1, -1), 0.8, C_STEEL), ('LEFTPADDING', (0, 0), (-1, -1), 6),
            ('TOPPADDING', (0, 0), (-1, -1), 4), ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ]))

        filas_det = [
            _fila('Remuneración básica mensual', _m(f.get('Sueldo Base'))),
            _fila('Asignación familiar', _m(f.get('Asig. Fam.'))),
        ]
        if f.get('Rem. Computables'):
            filas_det.append(_fila('Remuneraciones computables (promedio)', _m(f.get('Rem. Computables'))))
        filas_det += [
            _fila('BASE COMPUTABLE', _m(f.get('Base Computable')), bold=True),
            _fila('Meses computados en el semestre', f.get('Meses', '')),
            _fila('Porcentaje aplicado', f.get('Factor', '')),
            _fila('Gratificación legal', _m(f.get('Gratificación'))),
            _fila('Bonificación extraordinaria (Ley 30334)', _m(f.get('Bono Ext.'))),
            _fila('TOTAL A PERCIBIR', _m(f.get('TOTAL')), bold=True),
        ]
        destacados = [i for i, (lbl, _) in enumerate(filas_det)
                      if lbl.text in ('BASE COMPUTABLE', 'TOTAL A PERCIBIR')]
        estilos = [('BACKGROUND', (0, i), (-1, i), C_LIGHT if i % 2 == 0 else C_WHITE)
                   for i in range(len(filas_det))]
        for i in destacados:
            estilos += [('BACKGROUND', (0, i), (-1, i), colors.HexColor("#D6E4F7")),
                        ('LINEABOVE', (0, i), (-1, i), 0.8, C_STEEL),
                        ('LINEBELOW', (0, i), (-1, i), 0.8, C_STEEL)]
        t_det = Table(filas_det, colWidths=[310, W - 310])
        t_det.setStyle(TableStyle([
            ('GRID', (0, 0), (-1, -1), 0.3, colors.HexColor("#CBD5E1")),
            ('LEFTPADDING', (0, 0), (-1, -1), 8), ('RIGHTPADDING', (0, 0), (-1, -1), 8),
            ('TOPPADDING', (0, 0), (-1, -1), 4), ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ] + estilos))

        t_firma = Table([[
            Paragraph(f"Generado: {datetime.date.today().strftime('%d/%m/%Y')}<br/>"
                      "Documento informativo: la gratificación figura como ingreso en la boleta de pago "
                      "del mes.", st_foot),
            Paragraph("___________________________<br/>Firma y Sello del Empleador",
                      ParagraphStyle('FirmE', fontName='Helvetica', fontSize=7, textColor=C_GRAY,
                                     alignment=TA_RIGHT, leading=10)),
        ]], colWidths=[W * 0.6, W * 0.4])
        t_firma.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'BOTTOM'), ('TOPPADDING', (0, 0), (-1, -1), 0)]))

        elementos += [
            Spacer(1, 4), t_hdr, Spacer(1, 6),
            Paragraph("CONSTANCIA DE GRATIFICACIÓN LEGAL", st_tit),
            Paragraph(f"{semestre_label}  —  Fecha límite de pago: {fecha_limite}", st_per),
            Spacer(1, 8), t_trab, Spacer(1, 10), t_det, Spacer(1, 24), t_firma, PageBreak(),
        ]

    if elementos:
        elementos.pop()  # último PageBreak
    else:
        elementos = [Paragraph("No hay gratificaciones para mostrar.",
                               ParagraphStyle('msg', fontName='Helvetica', fontSize=10))]
    doc.build(elementos)
    buf.seek(0)
    return buf


def _get_periodo_cts_from_filas(f: dict) -> str:
    """Extrae el período CTS del campo de período guardado en sesión."""
    return f.get('_periodo_cts', 'NOV-ABR')


def _anio_from_periodo_key(periodo_key_dep: str) -> int:
    try:
        return int(periodo_key_dep[3:])
    except Exception:
        return datetime.date.today().year


# ── Tab 1: Gratificaciones ─────────────────────────────────────────────────────

def _render_tab_gratificaciones(empresa_id: int, empresa_nombre: str,
                                 regimen_empresa: str, fecha_acogimiento):
    st.markdown("#### Cálculo de Gratificaciones")
    st.info(
        "Ley 27735 — Se paga 1 sueldo íntegro en Julio y Diciembre. "
        "Pequeña Empresa: 50% por ley. Micro Empresa: no es obligatoria, pero puede "
        "otorgarse de forma voluntaria (media o completa). "
        "Incluye Bonificación Extraordinaria (Ley 30334): 9%, o 6.75% si el trabajador tiene EPS."
    )

    # Gratificación voluntaria: por defecto, la política guardada en la empresa.
    _opciones_vol = list(OPCIONES_GRATI_VOLUNTARIA.keys())
    _pol_empresa = st.session_state.get('empresa_factor_grati', None)
    _idx_vol = next((i for i, k in enumerate(_opciones_vol)
                     if OPCIONES_GRATI_VOLUNTARIA[k] == _pol_empresa), 0)
    opcion_vol = st.radio(
        "Gratificación a otorgar", _opciones_vol, index=_idx_vol, horizontal=True,
        key="grati_voluntaria",
        help="Funciona como mínimo: si la ley obliga a pagar más (Régimen General o "
             "trabajadores con derechos adquiridos), se paga lo que manda la ley.",
    )
    factor_voluntario = OPCIONES_GRATI_VOLUNTARIA[opcion_vol]

    col1, col2, col3 = st.columns(3)
    semestre  = col1.selectbox("Semestre", list(SEMESTRES_GRATI.keys()),
                                format_func=lambda s: SEMESTRES_GRATI[s]['label'],
                                key="grati_semestre")
    _anios_g  = _anios_selector(datetime.date.today())
    anio      = col2.selectbox("Año", _anios_g,
                                index=_anios_g.index(datetime.date.today().year), key="grati_anio")
    mes_pago  = SEMESTRES_GRATI[semestre]['mes_pago']
    periodo_pago = f"{mes_pago:02d}-{anio}"
    col3.metric("Período de Pago", f"{'Julio' if mes_pago == 7 else 'Diciembre'} {anio}")

    if st.button("🧮 Calcular Gratificaciones", type="primary",
                  use_container_width=True, key="btn_calc_grati"):
        db = SessionLocal()
        try:
            # RMV vigente al mes de pago (julio/diciembre) — orden cronológico real.
            param = cargar_parametro_vigente(db, empresa_id, anio, mes_pago)
            if not param or not param.rmv:
                st.error(
                    f"No hay Parámetros Legales (RMV) registrados hasta **{periodo_pago}**. "
                    "Regístrelos en el módulo Parámetros Legales antes de calcular."
                )
                return
            rmv = float(param.rmv)

            trabajadores = (
                db.query(Trabajador)
                .filter(
                    Trabajador.empresa_id == empresa_id,
                    Trabajador.situacion == 'ACTIVO',
                    Trabajador.tipo_contrato != 'LOCADOR',
                )
                .order_by(Trabajador.nombres)
                .all()
            )

            # Conceptos "Computable Grati" percibidos con regularidad en el semestre
            ini_sem, fin_sem = rango_grati(semestre, anio)
            vars_sem   = cargar_variables_rango(db, empresa_id, periodo_keys_rango(ini_sem, fin_sem))
            nombres_cg = nombres_conceptos_computables_grati(db, empresa_id)
        finally:
            db.close()

        if not trabajadores:
            st.warning("No hay trabajadores de planilla activos.")
            return

        filas = []
        for t in trabajadores:
            extras_g = extras_computables_regulares(
                vars_sem.get(t.id, []), nombres_cg,
                meses_con_servicio(t.fecha_ingreso, getattr(t, 'fecha_cese', None), ini_sem, fin_sem),
            )
            r = calcular_gratificacion_trabajador(
                trabajador=t,
                semestre=semestre,
                anio=anio,
                rmv=rmv,
                regimen_empresa=regimen_empresa,
                fecha_acogimiento=fecha_acogimiento,
                factor_override=factor_voluntario,
                extras_computables=extras_g['total'],
            )
            obs_g = r['observaciones']
            if extras_g['no_regulares']:
                obs_g = " | ".join(x for x in [obs_g, "No regulares: " + ", ".join(extras_g['no_regulares'])] if x)
            filas.append({
                'Trabajador':      t.nombres,
                'DNI':             t.num_doc,
                'Sueldo Base':     t.sueldo_base,
                'Asig. Fam.':      round(r['monto_asig_fam'], 2),
                'Rem. Computables': r['extras_computables'],
                'Base Computable': r['base_computable'],
                'Factor':          f"{r['factor_grati']*100:.0f}%" + (" (voluntaria)" if r['es_voluntaria'] else ""),
                'Meses':           r['meses_computados'],
                'Gratificación':   r['monto_grati'],
                'Bono Ext.':       r['bono_9pct'],
                'TOTAL':           r['total'],
                'Aplica':          'Sí' if r['aplica'] else 'No',
                'Observaciones':   obs_g,
                '_concepto_key':   r['concepto_json_key'],
                '_trabajador_id':  t.id,
                '_monto_grati':    r['monto_grati'],
                '_aplica':         r['aplica'],
            })

        st.session_state['_grati_filas']       = filas
        st.session_state['_grati_periodo_pago'] = periodo_pago
        st.session_state['_grati_semestre']    = semestre
        st.session_state['_grati_anio']        = anio
        st.session_state.pop('_grati_mensaje', None)
        st.session_state.pop('_grati_envios', None)

    # ── Resultado y acciones (solo si ya se calculó) ──────────────────────────
    # Se dibuja desde la sesión, fuera del botón "Calcular", para que la tabla no
    # desaparezca al descargar el Excel o el PDF.
    filas = st.session_state.get('_grati_filas')
    if not filas:
        return

    periodo_pago_saved = st.session_state.get('_grati_periodo_pago', periodo_pago)
    df_show_saved = pd.DataFrame([{k: v for k, v in f.items() if not k.startswith('_')}
                                   for f in filas])

    # Estado frente a lo que ya está guardado en la base (vale aunque sea otra sesión).
    db_h = SessionLocal()
    try:
        guardado = {h['trabajador_id']: h['monto']
                    for h in historial_gratificaciones(db_h, empresa_id)
                    if h['periodo_key'] == periodo_pago_saved}
    finally:
        db_h.close()
    calculado = {f['_trabajador_id']: round(f['_monto_grati'], 2)
                 for f in filas if f['_aplica'] and f['_monto_grati'] > 0}
    ya_registrada = bool(calculado) and all(
        abs(guardado.get(t_id, 0) - monto) < 0.01 for t_id, monto in calculado.items())

    st.caption(f"Resultado del cálculo — pago **{periodo_pago_saved}**"
               + (" · ✅ **Ya registrada**" if ya_registrada else ""))
    if st.session_state.get('_grati_mensaje'):
        st.success(st.session_state['_grati_mensaje'])
    elif guardado and not ya_registrada:
        st.warning(
            f"Ya hay gratificaciones guardadas en **{periodo_pago_saved}** que no coinciden con "
            "este cálculo (vea el historial abajo). Si presiona Registrar, se reemplazan."
        )
    total_grati = sum(f['_monto_grati'] for f in filas if f['_aplica'])
    total_bono  = sum(f['Bono Ext.']    for f in filas if f['_aplica'])
    m1, m2, m3 = st.columns(3)
    m1.metric("Total Gratificaciones", f"S/ {total_grati:,.2f}")
    m2.metric("Total Bono Extraordinario", f"S/ {total_bono:,.2f}")
    m3.metric("Costo Total Empresa",   f"S/ {total_grati + total_bono:,.2f}")
    st.dataframe(df_show_saved, use_container_width=True, hide_index=True)

    st.markdown("---")
    col_a, col_b, col_c = st.columns(3)

    buf_xl = _excel_beneficios(df_show_saved,
                                f"Gratificaciones {SEMESTRES_GRATI[st.session_state.get('_grati_semestre','ENE-JUN')]['label']} {st.session_state.get('_grati_anio', anio)}")
    col_a.download_button("📊 Descargar Excel", data=buf_xl,
                           file_name=f"Gratificaciones_{periodo_pago_saved}.xlsx",
                           key="dl_grati_xl", use_container_width=True)

    buf_pdf = _pdf_beneficios(df_show_saved,
                               f"Gratificaciones — Período {periodo_pago_saved}",
                               empresa_nombre)
    col_b.download_button("📄 Descargar PDF", data=buf_pdf,
                           file_name=f"Gratificaciones_{periodo_pago_saved}.pdf",
                           mime="application/pdf", key="dl_grati_pdf", use_container_width=True)

    # Constancia informativa por trabajador (PDF) y su envío por correo.
    filas_aplica_g = [f for f in filas if f['_aplica'] and f['_monto_grati'] > 0]
    _sem_label_g = SEMESTRES_GRATI[st.session_state.get('_grati_semestre', 'ENE-JUN')]['label']
    _anio_g_saved = st.session_state.get('_grati_anio', anio)
    _etiqueta_g = f"{_sem_label_g} {_anio_g_saved}"
    ruc_g = st.session_state.get('empresa_activa_ruc', '')
    dom_g = st.session_state.get('empresa_activa_domicilio', '')
    rep_g = st.session_state.get('empresa_activa_representante', '')
    if filas_aplica_g:
        db_c = SessionLocal()
        try:
            buf_const = generar_pdf_constancia_gratificacion(
                filas_aplica_g, empresa_nombre, ruc_g, dom_g, rep_g,
                _etiqueta_g, periodo_pago_saved, db_c)
        finally:
            db_c.close()
        st.download_button("📋 Constancias de gratificación (PDF)", data=buf_const,
                           file_name=f"Constancias_Gratificacion_{periodo_pago_saved}.pdf",
                           mime="application/pdf", key="dl_grati_const")
        _render_envio_constancias_grati(
            empresa_id, empresa_nombre, filas_aplica_g, ya_registrada, _etiqueta_g,
            periodo_pago_saved, ruc_g, dom_g, rep_g)

    if col_c.button("💾 Registrar en Planilla", type="primary",
                     use_container_width=True, key="btn_reg_grati",
                     help=f"Guarda los montos en las variables del período {periodo_pago_saved}"):
        db2 = SessionLocal()
        registrado_ok = False
        try:
            if planilla_cerrada(db2, empresa_id, periodo_pago_saved):
                st.error(
                    f"🔒 La planilla de **{periodo_pago_saved}** ya está CERRADA. "
                    "Un Supervisor debe reabrirla antes de registrar gratificaciones."
                )
                return
            registrados = registrar_gratificaciones(
                db2, empresa_id, periodo_pago_saved, filas,
                usuario=st.session_state.get('usuario_logueado'),
            )
            st.session_state['_grati_mensaje'] = (
                f"✅ Gratificaciones registradas para {registrados} trabajador(es) "
                f"en el período **{periodo_pago_saved}**. "
                f"La Bonificación Extraordinaria se calculará automáticamente en Cálculo de Planilla."
            )
            registrado_ok = True
        except Exception as e:
            db2.rollback()
            st.error(f"Error al registrar: {e}")
        finally:
            db2.close()
        if registrado_ok:
            st.rerun()  # redibuja con la marca "Ya registrada" y el historial al día


def _render_envio_constancias_grati(empresa_id, empresa_nombre, filas_aplica, registrada,
                                    etiqueta, periodo_pago, ruc, domicilio, rep):
    """Envío opcional de la constancia a cada trabajador. Solo se habilita con la
    gratificación ya registrada, para no enviar montos aún no aprobados."""
    from core.use_cases.envio_correos import (
        encriptar_pdf_en_memoria, enviar_constancia_gratificacion_por_correo)

    st.markdown("##### 📧 Envío de constancias por correo (opcional)")
    if not registrada:
        st.info("Registre la gratificación en planilla para habilitar el envío de las constancias.")
        return

    db = SessionLocal()
    try:
        ids = [f['_trabajador_id'] for f in filas_aplica]
        correos = {
            t.id: (t.correo_electronico or '').strip()
            for t in db.query(Trabajador).filter(
                Trabajador.empresa_id == empresa_id, Trabajador.id.in_(ids)).all()
        }
        con_correo = [f for f in filas_aplica if correos.get(f['_trabajador_id'])]
        sin_correo = [f['Trabajador'] for f in filas_aplica if not correos.get(f['_trabajador_id'])]
        st.caption(f"{len(con_correo)} trabajador(es) con correo registrado. "
                   "Cada PDF va protegido con el DNI del trabajador como contraseña.")
        if sin_correo:
            st.warning("Sin correo en el Maestro de Personal (no se les enviará): " + ", ".join(sin_correo))

        if con_correo and st.button(f"📧 Enviar {len(con_correo)} constancia(s) por correo",
                                    type="primary", key="btn_enviar_const_grati"):
            resultados = []
            progreso = st.progress(0.0, text="Enviando constancias…")
            for i, f in enumerate(con_correo, start=1):
                correo = correos[f['_trabajador_id']]
                try:
                    pdf = generar_pdf_constancia_gratificacion(
                        [f], empresa_nombre, ruc, domicilio, rep, etiqueta, periodo_pago, db)
                    res = enviar_constancia_gratificacion_por_correo(
                        correo, f['Trabajador'], empresa_nombre,
                        encriptar_pdf_en_memoria(pdf, str(f['DNI'])), etiqueta)
                except Exception as e:
                    res = str(e)
                resultados.append({
                    'Trabajador': f['Trabajador'], 'Correo': correo,
                    'Estado': '✅ Enviado' if res is True else '❌ Error',
                    'Detalle': '' if res is True else str(res)[:200],
                })
                progreso.progress(i / len(con_correo), text=f"Enviando… {i}/{len(con_correo)}")
            progreso.empty()
            st.session_state['_grati_envios'] = resultados
    finally:
        db.close()

    resultados = st.session_state.get('_grati_envios')
    if resultados:
        ok = sum(1 for r in resultados if r['Estado'].startswith('✅'))
        (st.success if ok == len(resultados) else st.warning)(
            f"Constancias enviadas: {ok} de {len(resultados)}.")
        st.dataframe(pd.DataFrame(resultados), use_container_width=True, hide_index=True)


def _render_historial_gratificaciones(empresa_id: int, empresa_nombre: str):
    st.markdown("---")
    st.markdown("##### Historial de Gratificaciones Registradas")
    db = SessionLocal()
    try:
        historial = historial_gratificaciones(db, empresa_id)
    finally:
        db.close()
    if not historial:
        st.info("Sin gratificaciones registradas aún.")
        return

    periodos = list(dict.fromkeys(h['periodo_key'] for h in historial))
    periodo = st.selectbox("Período de pago", periodos, key=f"grati_hist_periodo_{empresa_id}")
    filas = [h for h in historial if h['periodo_key'] == periodo]
    estado = filas[0]['estado_planilla']
    st.caption(
        f"{len(filas)} trabajador(es) · Total S/ {sum(h['monto'] for h in filas):,.2f} · "
        f"Planilla {periodo}: **{estado or 'aún sin calcular'}**"
    )
    df = pd.DataFrame([{
        'Trabajador':     h['trabajador'],
        'DNI':            h['dni'],
        'Gratificación':  h['monto'],
        'Registrada el':  h['fecha'] or '—',
        'Registrada por': h['usuario'] or '—',
        'Depositado':     h['pago_monto'],
        'Fecha de pago':  h['pago_fecha'] or 'Pendiente',
    } for h in filas])
    st.dataframe(df, use_container_width=True, hide_index=True)
    st.download_button(
        "📊 Descargar historial (Excel)",
        data=_excel_beneficios(df, f"Gratificaciones registradas {periodo} — {empresa_nombre}"),
        file_name=f"Gratificaciones_registradas_{periodo}.xlsx",
        key="dl_grati_hist",
    )
    _render_confirmacion_pago(empresa_id, periodo, filas, estado)


def _render_confirmacion_pago(empresa_id: int, periodo: str, filas: list, estado: str):
    """Confirma que la gratificación ya se depositó, para que la planilla del mes la descuente."""
    st.markdown("##### 💰 Confirmación de pago")
    pendientes = [h for h in filas if h['pago_monto'] <= 0]
    confirmados = len(filas) - len(pendientes)
    if confirmados:
        st.success(
            f"Pago confirmado para {confirmados} trabajador(es). La boleta de {periodo} mostrará "
            "la gratificación como ingreso y la descontará como ya pagada."
        )
    if estado == 'CERRADA':
        st.warning(
            f"La planilla de {periodo} está CERRADA. Para confirmar o anular pagos, un Supervisor "
            "debe reabrirla; después hay que volver a calcularla y cerrarla."
        )
        return

    if pendientes:
        st.caption("Confirme solo lo que YA se depositó. Si a alguien se le depositó un monto "
                   "distinto, corríjalo en la columna «Monto depositado».")
        editado = st.data_editor(
            pd.DataFrame([{
                'Trabajador': h['trabajador'], 'Gratificación + bono': h['total'],
                'Monto depositado': h['total'],
            } for h in pendientes]),
            disabled=['Trabajador', 'Gratificación + bono'], hide_index=True,
            use_container_width=True, key=f"grati_pago_editor_{empresa_id}_{periodo}",
        )
        mes, anio = int(periodo[:2]), int(periodo[3:])
        fecha = st.date_input("Fecha del depósito", value=datetime.date(anio, mes, 15),
                              format="DD/MM/YYYY", key=f"grati_pago_fecha_{empresa_id}_{periodo}")
        if st.button(f"✅ Confirmar pago de {len(pendientes)} gratificación(es)", type="primary",
                     key=f"btn_conf_grati_{empresa_id}"):
            montos = {h['trabajador_id']: m
                      for h, m in zip(pendientes, editado['Monto depositado'].tolist())}
            _aplicar_pago(lambda db: confirmar_pago(
                db, empresa_id, periodo, montos, fecha, st.session_state.get('usuario_logueado')))
    if confirmados:
        if st.button("↩️ Anular confirmación de este período", key=f"btn_anular_grati_{empresa_id}"):
            _aplicar_pago(lambda db: anular_pago(db, empresa_id, periodo))
    if estado:
        st.info(f"La planilla de {periodo} ya estaba calculada: después de confirmar o anular, "
                "vuelva a calcularla en «Cálculo de Planilla».")


def _aplicar_pago(accion):
    db = SessionLocal()
    try:
        accion(db)
    except Exception as e:
        db.rollback()
        st.error(str(e))
        return
    finally:
        db.close()
    st.rerun()


# ── Tab 2: CTS ────────────────────────────────────────────────────────────────

def _render_tab_cts(empresa_id: int, empresa_nombre: str,
                    regimen_empresa: str, fecha_acogimiento):
    st.markdown("#### Cálculo de CTS — Compensación por Tiempo de Servicios")
    st.info(
        "D.L. 650 — Depósito en Mayo (cubre Nov–Abr) y Noviembre (cubre May–Oct). "
        "Base: Sueldo + Asig.Fam + 1/6 de la gratificación del semestre. "
        "Pequeña Empresa: 50%. Micro Empresa: no aplica. No afecta 5ta categoría."
    )

    hoy = datetime.date.today()
    periodo_sug, anio_sug = _periodo_cts_sugerido(hoy)
    anios = _anios_selector(hoy)
    if anio_sug not in anios:
        anios.append(anio_sug)
    col1, col2 = st.columns(2)
    periodos = list(PERIODOS_CTS.keys())
    periodo_cts = col1.selectbox("Período CTS", periodos,
                                  index=periodos.index(periodo_sug),
                                  format_func=lambda p: PERIODOS_CTS[p]['label'],
                                  key="cts_periodo")
    anio_dep    = col2.selectbox("Año de depósito", anios,
                                  index=anios.index(anio_sug), key="cts_anio")
    mes_dep     = PERIODOS_CTS[periodo_cts]['mes_deposito']
    periodo_key_dep = f"{mes_dep:02d}-{anio_dep}"

    st.caption(
        f"Período cubierto: {PERIODOS_CTS[periodo_cts]['label']} — "
        f"Depósito límite: {'15 de Mayo' if mes_dep == 5 else '15 de Noviembre'} {anio_dep}"
    )

    # ── Info sobre detección automática de gratificación ──────────────────────
    _gk = _grati_periodo_key(periodo_cts, anio_dep)
    _sem_label = SEMESTRES_GRATI[_semestre_grati(periodo_cts)]['label']
    _anio_g    = _anio_grati(periodo_cts, anio_dep)
    st.info(
        f"**Gratificación de referencia (1/6 grati):** se obtiene automáticamente "
        f"del período **{_gk}** ({_sem_label} {_anio_g}) registrado en Cálculo de Planilla. "
        f"Si no está disponible, se calcula de forma estimada con el régimen actual del trabajador. "
        f"La columna **'Fuente'** indica el origen: *planilla* o *estimado*."
    )

    if st.button("🧮 Calcular CTS", type="primary",
                  use_container_width=True, key="btn_calc_cts"):
        db = SessionLocal()
        try:
            empresa_obj    = db.query(Empresa).filter_by(id=empresa_id).first()
            factor_override = getattr(empresa_obj, 'factor_proyeccion_grati', None)

            # RMV vigente al cierre del semestre (abril u octubre), no "el último
            # registro" — ordenar periodo_key como texto elegía meses equivocados.
            inicio_cts, fin_cts = rango_cts(periodo_cts, anio_dep)
            pk_cierre = f"{fin_cts.month:02d}-{fin_cts.year}"
            param = cargar_parametro_vigente(db, empresa_id, fin_cts.year, fin_cts.month)
            if not param or not param.rmv:
                st.error(
                    f"No hay Parámetros Legales (RMV) registrados hasta **{pk_cierre}**. "
                    "Regístrelos en el módulo Parámetros Legales antes de calcular la CTS."
                )
                return
            rmv = float(param.rmv)
            if param.periodo_key != pk_cierre:
                st.caption(f"RMV tomada de los parámetros de **{param.periodo_key}** "
                           f"(no hay registro propio para {pk_cierre}).")

            # Datos del semestre: suspensiones/faltas y conceptos computables por
            # trabajador, y el sueldo con que se calculó la planilla del mes de cierre.
            pks_semestre   = periodo_keys_rango(inicio_cts, fin_cts)
            vars_semestre  = cargar_variables_rango(db, empresa_id, pks_semestre)
            nombres_comp   = nombres_conceptos_computables_cts(db, empresa_id)
            sueldos_cierre = sueldos_de_planilla(db, empresa_id, pk_cierre)

            trabajadores = (
                db.query(Trabajador)
                .filter(
                    Trabajador.empresa_id == empresa_id,
                    Trabajador.situacion == 'ACTIVO',
                    Trabajador.tipo_contrato != 'LOCADOR',
                )
                .order_by(Trabajador.nombres)
                .all()
            )

            grati_pk = _grati_periodo_key(periodo_cts, anio_dep)
            sem_grati = _semestre_grati(periodo_cts)
            anio_g    = _anio_grati(periodo_cts, anio_dep)

            filas = []
            for t in trabajadores:
                # ── 1. Intentar leer grati registrada en VariablesMes ──────────
                v_grati = db.query(VariablesMes).filter_by(
                    empresa_id=empresa_id,
                    trabajador_id=t.id,
                    periodo_key=grati_pk,
                ).first()
                grati_val   = 0.0
                grati_fuente = "sin dato"
                if v_grati:
                    cj = json.loads(v_grati.conceptos_json or '{}')
                    grati_val = float(cj.get("GRATIFICACION (JUL/DIC)", 0.0))
                    if grati_val > 0:
                        grati_fuente = "planilla"

                # ── 2. Si no hay, calcular grati teórica como estimado ─────────
                if grati_val == 0.0:
                    rg = calcular_gratificacion_trabajador(
                        trabajador=t,
                        semestre=sem_grati,
                        anio=anio_g,
                        rmv=rmv,
                        regimen_empresa=regimen_empresa,
                        fecha_acogimiento=fecha_acogimiento,
                        factor_override=factor_override,
                    )
                    grati_val    = rg['monto_grati']
                    grati_fuente = "estimado"

                # ── 3. Datos del semestre ────────────────────────────────────
                v_sem = vars_semestre.get(t.id, [])
                dias_no_comp = dias_no_computables_cts(v_sem)
                n_meses_serv = meses_con_servicio(t.fecha_ingreso, getattr(t, 'fecha_cese', None),
                                                  inicio_cts, fin_cts)
                extras = extras_computables_cts(v_sem, nombres_comp, n_meses_serv)
                sueldo_cierre = sueldos_cierre.get(str(t.num_doc))
                fuente_sueldo = f"planilla {pk_cierre}" if sueldo_cierre is not None else "maestro (actual)"

                r = calcular_cts_trabajador(
                    trabajador=t,
                    periodo=periodo_cts,
                    anio_deposito=anio_dep,
                    rmv=rmv,
                    grati_semestral=grati_val,
                    regimen_empresa=regimen_empresa,
                    fecha_acogimiento=fecha_acogimiento,
                    extras_computables=extras['total'],
                    dias_no_computables=dias_no_comp,
                    remuneracion_basica=sueldo_cierre,
                )
                obs_cts = r['observaciones']
                if sueldo_cierre is None:
                    obs_cts = " | ".join(x for x in [obs_cts, f"Sueldo del maestro: no hay planilla {pk_cierre}"] if x)
                if extras['no_regulares']:
                    obs_cts = " | ".join(x for x in [obs_cts, "No regulares: " + ", ".join(extras['no_regulares'])] if x)
                filas.append({
                    'Trabajador':    t.nombres,
                    'DNI':           t.num_doc,
                    'Sueldo Base':   r['sueldo_base_usado'],
                    'Fuente Sueldo': fuente_sueldo,
                    'Asig. Fam.':    round(r['monto_asig_fam'], 2),
                    'Rem. Computables': r['extras_computables'],
                    'Días no comp.': r['dias_no_computables'],
                    'Grati Ref.':    round(grati_val, 2),
                    'Fuente':        grati_fuente,
                    '1/6 Grati':     r['sexto_grati'],
                    'Base CTS':      r['base_cts'],
                    'Factor':        f"{r['factor_cts']*100:.0f}%",
                    'Meses':         r['meses_computados'],
                    'Depósito CTS':  r['monto_cts'],
                    'Período':       r['periodo_label'],
                    'Observaciones': obs_cts,
                    '_trabajador_id': t.id,
                    '_sueldo_usado':  r['sueldo_base_usado'],
                    '_extras':        r['extras_computables'],
                    '_dias_no_comp':  r['dias_no_computables'],
                    '_dias_sueltos':  r['dias_sueltos'],
                    '_monto_cts':     r['monto_cts'],
                    '_base_cts':      r['base_cts'],
                    '_sexto_grati':   r['sexto_grati'],
                    '_meses':         r['meses_computados'],
                    '_factor':        r['factor_cts'],
                    '_aplica':        r['aplica'],
                    '_grati_val':     grati_val,
                    '_grati_fuente':  grati_fuente,
                    '_regimen_trab':  r.get('regimen_trab', regimen_empresa),
                    '_periodo_cts':   periodo_cts,
                })
        finally:
            db.close()

        if not filas:
            st.warning("No hay trabajadores de planilla activos.")
            return

        st.session_state['_cts_filas']           = filas
        st.session_state['_cts_periodo_key_dep'] = periodo_key_dep
        st.session_state['_cts_periodo_cts']     = periodo_cts
        st.session_state['_cts_anio_dep']        = anio_dep
        st.session_state['_cts_grati_pk']        = grati_pk
        st.session_state['_cts_registrado']      = False
        st.session_state.pop('_cts_envios', None)

    # ── Acciones ──────────────────────────────────────────────────────────────
    filas = st.session_state.get('_cts_filas')
    if not filas:
        return

    periodo_key_dep_saved = st.session_state.get('_cts_periodo_key_dep', periodo_key_dep)
    periodo_cts_saved     = st.session_state.get('_cts_periodo_cts', periodo_cts)
    anio_dep_saved        = st.session_state.get('_cts_anio_dep', anio_dep)
    registrado            = bool(st.session_state.get('_cts_registrado'))

    # DataFrame para pantalla (todas las columnas)
    df_show_saved = pd.DataFrame([{k: v for k, v in f.items() if not k.startswith('_')}
                                   for f in filas])

    # Resultado del cálculo: se dibuja desde la sesión (no dentro del botón
    # "Calcular") para que no desaparezca al descargar el Excel o los PDF.
    st.caption(f"Resultado del cálculo — depósito **{periodo_key_dep_saved}**"
               + (" · ✅ depósitos registrados" if registrado else ""))
    total_cts = sum(f['_monto_cts'] for f in filas if f['_aplica'])
    n_aplica  = sum(1 for f in filas if f['_aplica'])
    n_estim   = sum(1 for f in filas if f['_grati_fuente'] == 'estimado')
    m1, m2, m3 = st.columns(3)
    m1.metric("Total a Depositar", f"S/ {total_cts:,.2f}")
    m2.metric("N° Trabajadores",   str(n_aplica))
    m3.metric("Con grati estimada", str(n_estim),
              help="Trabajadores cuya gratificación fue calculada teóricamente por no estar registrada en planilla")
    if n_estim > 0:
        st.warning(
            f"⚠️ {n_estim} trabajador(es) tienen gratificación **estimada** "
            f"(no registrada en el período {st.session_state.get('_cts_grati_pk', '')}). "
            f"Para mayor precisión, calcula y registra las gratificaciones en la pestaña 🎁 Gratificaciones primero."
        )
    st.dataframe(df_show_saved, use_container_width=True, hide_index=True)

    # Solo trabajadores con depósito a declarar
    filas_aplica = [f for f in filas if f['_aplica'] and f['_monto_cts'] > 0]
    if periodo_cts_saved == 'NOV-ABR':
        _per_lab = f"NOV {anio_dep_saved - 1} – ABR {anio_dep_saved}"
    else:
        _per_lab = f"MAY {anio_dep_saved} – OCT {anio_dep_saved}"

    st.markdown("---")
    empresa_ruc = st.session_state.get('empresa_activa_ruc', '')
    empresa_dom = st.session_state.get('empresa_activa_domicilio', '')
    empresa_rep = st.session_state.get('empresa_activa_representante', '')

    col_a, col_b, col_c, col_d = st.columns(4)

    buf_xl = _excel_beneficios(df_show_saved,
                                f"CTS {PERIODOS_CTS[periodo_cts_saved]['label']} {anio_dep_saved}")
    col_a.download_button("📊 Excel Banco", data=buf_xl,
                           file_name=f"CTS_{periodo_key_dep_saved}.xlsx",
                           key="dl_cts_xl", use_container_width=True)

    if filas_aplica:
        buf_pdf = _pdf_declaracion_cts(
            filas_aplica,
            f"Declaración Depósito CTS — {periodo_key_dep_saved}",
            empresa_nombre, empresa_ruc, empresa_dom,
            periodo_label=filas_aplica[0].get('Período', ''),
        )
    else:
        buf_pdf = _pdf_beneficios(df_show_saved,
                                   f"Depósito CTS — {periodo_key_dep_saved}",
                                   empresa_nombre)
    col_b.download_button("📄 PDF Declaración", data=buf_pdf,
                           file_name=f"CTS_{periodo_key_dep_saved}.pdf",
                           mime="application/pdf", key="dl_cts_pdf", use_container_width=True)

    # PDF de liquidaciones individuales
    if filas_aplica:
        db_liq = SessionLocal()
        try:
            buf_liq = generar_pdf_liquidacion_cts_individual(
                filas=filas_aplica,
                empresa_nombre=empresa_nombre,
                empresa_ruc=empresa_ruc,
                empresa_domicilio=empresa_dom,
                empresa_rep=empresa_rep,
                periodo_label=_per_lab,
                periodo_key_dep=periodo_key_dep_saved,
                db_session=db_liq,
            )
        finally:
            db_liq.close()
        col_c.download_button("📋 Liquidaciones Ind.", data=buf_liq,
                               file_name=f"Liquidaciones_CTS_{periodo_key_dep_saved}.pdf",
                               mime="application/pdf", key="dl_cts_liq",
                               use_container_width=True)
    else:
        col_c.info("Sin liquidaciones aplicables")

    if col_d.button("💾 Registrar Depósitos", type="primary",
                     use_container_width=True, key="btn_reg_cts",
                     help="Guarda los depósitos en la tabla histórica de CTS"):
        db3 = SessionLocal()
        try:
            registrados = 0
            omitidos_depositados = []
            if periodo_cts_saved == 'NOV-ABR':
                periodo_label_str = f"NOV {anio_dep_saved - 1} – ABR {anio_dep_saved}"
            else:
                periodo_label_str = f"MAY {anio_dep_saved} – OCT {anio_dep_saved}"

            for f in filas:
                if not f['_aplica'] or f['_monto_cts'] <= 0:
                    continue
                dep = db3.query(DepositoCTS).filter_by(
                    empresa_id=empresa_id,
                    trabajador_id=f['_trabajador_id'],
                    periodo_key_deposito=periodo_key_dep_saved,
                ).first()
                if dep and dep.estado == 'DEPOSITADO':
                    # Un depósito ya efectuado es un hecho contable: no se reescribe el monto.
                    # Solo se guarda el detalle (para reimprimir) si coincide con lo depositado.
                    if not dep.detalle_json and abs((dep.monto or 0) - f['_monto_cts']) < 0.01:
                        dep.detalle_json = json.dumps(f, default=str)
                    else:
                        omitidos_depositados.append(f['Trabajador'])
                    continue
                if dep:
                    dep.detalle_json     = json.dumps(f, default=str)
                    dep.base_computable  = f['_base_cts']
                    dep.sexto_grati      = f['_sexto_grati']
                    dep.meses_computados = f['_meses']
                    dep.factor           = f['_factor']
                    dep.monto            = f['_monto_cts']
                else:
                    dep = DepositoCTS(
                        empresa_id=empresa_id,
                        trabajador_id=f['_trabajador_id'],
                        periodo_label=periodo_label_str,
                        periodo_key_deposito=periodo_key_dep_saved,
                        base_computable=f['_base_cts'],
                        sexto_grati=f['_sexto_grati'],
                        meses_computados=f['_meses'],
                        factor=f['_factor'],
                        monto=f['_monto_cts'],
                        detalle_json=json.dumps(f, default=str),
                        estado='PENDIENTE',
                    )
                    db3.add(dep)
                registrados += 1
            db3.commit()
            st.success(
                f"✅ CTS registrada para {registrados} trabajador(es). "
                f"Período: **{periodo_label_str}** → depósito en **{periodo_key_dep_saved}**."
            )
            if omitidos_depositados:
                st.warning(
                    f"{len(omitidos_depositados)} trabajador(es) no se modificaron porque su CTS "
                    f"de este periodo ya figura como DEPOSITADA: " + ", ".join(omitidos_depositados)
                )
            st.session_state['_cts_registrado'] = True
            registrado = True
        except Exception as e:
            db3.rollback()
            st.error(f"Error al registrar: {e}")
        finally:
            db3.close()

    _render_envio_liquidaciones_cts(
        empresa_id, empresa_nombre, filas_aplica, registrado, _per_lab,
        periodo_key_dep_saved, empresa_ruc, empresa_dom, empresa_rep,
    )


def _cargar_deposito_en_pantalla(deps_periodo: list, periodo_key_dep: str) -> int:
    """Rearma en pantalla el resultado de un depósito ya registrado (con sus PDF, Excel y
    envío por correo) a partir del detalle guardado. Devuelve cuántas filas cargó."""
    filas = []
    for d in deps_periodo:
        if not d.detalle_json:
            continue
        try:
            filas.append(json.loads(d.detalle_json))
        except (ValueError, TypeError):
            continue
    if not filas:
        return 0
    filas.sort(key=lambda f: str(f.get('Trabajador', '')))
    st.session_state['_cts_filas'] = filas
    st.session_state['_cts_periodo_key_dep'] = periodo_key_dep
    st.session_state['_cts_periodo_cts'] = filas[0].get('_periodo_cts', 'MAY-OCT')
    st.session_state['_cts_anio_dep'] = _anio_from_periodo_key(periodo_key_dep)
    st.session_state['_cts_grati_pk'] = ''
    st.session_state['_cts_registrado'] = True
    st.session_state.pop('_cts_envios', None)
    return len(filas)


def _render_historial_cts(empresa_id: int):
    # ── Historial de depósitos registrados ────────────────────────────────────
    st.markdown("---")
    st.markdown("##### Historial de Depósitos CTS Registrados")
    db4 = SessionLocal()
    try:
        deps = (
            db4.query(DepositoCTS)
            .filter_by(empresa_id=empresa_id)
            .order_by(DepositoCTS.periodo_key_deposito.desc())
            .all()
        )
        if not deps:
            st.info("Sin depósitos registrados aún.")
        else:
            hist = pd.DataFrame([{
                'Período':       d.periodo_label or d.periodo_key_deposito,
                'Mes Depósito':  d.periodo_key_deposito,
                'Trabajador':    d.trabajador.nombres,
                'DNI':           d.trabajador.num_doc,
                'Base CTS':      d.base_computable,
                '1/6 Grati':     d.sexto_grati,
                'Meses':         d.meses_computados,
                'Factor':        f"{d.factor*100:.0f}%",
                'Monto':         d.monto,
                'Estado':        d.estado,
                'Fec. Depósito': d.fecha_deposito.strftime('%d/%m/%Y') if d.fecha_deposito else '—',
            } for d in deps])
            st.dataframe(hist, use_container_width=True, hide_index=True)

            st.markdown("**Ver PDF, Excel y envío por correo de un depósito registrado:**")
            periodos_hist = list(dict.fromkeys(d.periodo_key_deposito for d in deps))
            per_ver = st.selectbox("Depósito", periodos_hist, key=f"cts_per_ver_{empresa_id}")
            deps_ver = [d for d in deps if d.periodo_key_deposito == per_ver]
            con_detalle = [d for d in deps_ver if d.detalle_json]
            if con_detalle:
                if st.button(f"📂 Cargar depósito {per_ver} ({len(con_detalle)} trabajador(es))",
                             key=f"btn_cargar_cts_{empresa_id}"):
                    _cargar_deposito_en_pantalla(con_detalle, per_ver)
                    st.rerun()  # los documentos aparecen arriba, en la sección de resultados
                if len(con_detalle) < len(deps_ver):
                    st.caption(f"{len(deps_ver) - len(con_detalle)} trabajador(es) de este depósito "
                               "no tienen detalle guardado y no aparecerán.")
            else:
                st.info(
                    "Este depósito se registró antes de que el sistema guardara el detalle del cálculo. "
                    "Para tener sus documentos: calcule el mismo período y presione «Registrar "
                    "Depósitos». Los montos de depósitos ya efectuados no se modifican."
                )

            st.markdown("**Marcar depósito como realizado:**")
            opciones_pend = list({d.periodo_key_deposito for d in deps if d.estado == 'PENDIENTE'})
            if opciones_pend:
                per_marcar     = st.selectbox("Período a confirmar",
                                              sorted(opciones_pend, reverse=True),
                                              key="cts_per_marcar")
                fecha_dep_conf = st.date_input("Fecha de depósito efectivo",
                                               value=datetime.date.today(),
                                               key="cts_fecha_dep")
                if st.button("✅ Confirmar Depósito", key="btn_conf_cts"):
                    for d in deps:
                        if d.periodo_key_deposito == per_marcar and d.estado == 'PENDIENTE':
                            d.estado = 'DEPOSITADO'
                            d.fecha_deposito = fecha_dep_conf
                    db4.commit()
                    st.success(f"Depósito de {per_marcar} marcado como DEPOSITADO.")
                    st.rerun()
    finally:
        db4.close()


# ── Render principal ───────────────────────────────────────────────────────────

def _render_envio_liquidaciones_cts(empresa_id, empresa_nombre, filas_aplica, registrado,
                                    periodo_label, periodo_key_dep, empresa_ruc,
                                    empresa_dom, empresa_rep):
    """Envío por correo de la hoja de liquidación de CTS de cada trabajador. Solo se
    habilita después de "Registrar Depósitos", para no enviar montos aún no aprobados."""
    from core.use_cases.envio_correos import encriptar_pdf_en_memoria, enviar_liquidacion_cts_por_correo

    st.markdown("##### 📧 Envío de liquidaciones por correo")
    if not filas_aplica:
        return
    if not registrado:
        st.info("Registre los depósitos para habilitar el envío de las liquidaciones a cada trabajador.")
        return

    db = SessionLocal()
    try:
        ids = [f['_trabajador_id'] for f in filas_aplica]
        correos = {
            t.id: (t.correo_electronico or '').strip()
            for t in db.query(Trabajador).filter(
                Trabajador.empresa_id == empresa_id, Trabajador.id.in_(ids)
            ).all()
        }
        con_correo = [f for f in filas_aplica if correos.get(f['_trabajador_id'])]
        sin_correo = [f['Trabajador'] for f in filas_aplica if not correos.get(f['_trabajador_id'])]

        st.caption(f"{len(con_correo)} trabajador(es) con correo registrado. "
                   "Cada PDF va protegido con el DNI del trabajador como contraseña.")
        if sin_correo:
            st.warning("Sin correo en el Maestro de Personal (no se les enviará): " + ", ".join(sin_correo))

        if con_correo and st.button(f"📧 Enviar {len(con_correo)} liquidación(es) por correo",
                                    type="primary", key="btn_enviar_cts"):
            resultados = []
            progreso = st.progress(0.0, text="Enviando liquidaciones…")
            for i, f in enumerate(con_correo, start=1):
                correo = correos[f['_trabajador_id']]
                try:
                    pdf = generar_pdf_liquidacion_cts_individual(
                        filas=[f], empresa_nombre=empresa_nombre, empresa_ruc=empresa_ruc,
                        empresa_domicilio=empresa_dom, empresa_rep=empresa_rep,
                        periodo_label=periodo_label, periodo_key_dep=periodo_key_dep,
                        db_session=db,
                    )
                    pdf_enc = encriptar_pdf_en_memoria(pdf, str(f['DNI']))
                    res = enviar_liquidacion_cts_por_correo(
                        correo, f['Trabajador'], empresa_nombre, pdf_enc, periodo_label,
                    )
                except Exception as e:
                    res = str(e)
                resultados.append({
                    'Trabajador': f['Trabajador'], 'Correo': correo,
                    'Estado': '✅ Enviado' if res is True else '❌ Error',
                    'Detalle': '' if res is True else str(res)[:200],
                })
                progreso.progress(i / len(con_correo), text=f"Enviando… {i}/{len(con_correo)}")
            progreso.empty()
            st.session_state['_cts_envios'] = resultados
    finally:
        db.close()

    resultados = st.session_state.get('_cts_envios')
    if resultados:
        ok = sum(1 for r in resultados if r['Estado'].startswith('✅'))
        (st.success if ok == len(resultados) else st.warning)(
            f"Liquidaciones enviadas: {ok} de {len(resultados)}."
        )
        st.dataframe(pd.DataFrame(resultados), use_container_width=True, hide_index=True)


def render():
    empresa_id        = st.session_state.get('empresa_activa_id')
    empresa_nombre    = st.session_state.get('empresa_activa_nombre', '')
    regimen_empresa   = st.session_state.get('empresa_activa_regimen', 'Régimen General')
    fecha_acogimiento = st.session_state.get('empresa_acogimiento', None)

    if not empresa_id:
        st.warning("⚠️ Seleccione una empresa para continuar.")
        return

    st.title("🏦 Gratificaciones y CTS")
    st.markdown(f"**Empresa:** {empresa_nombre} | **Régimen:** {regimen_empresa}")
    st.markdown("---")

    tab_grati, tab_cts = st.tabs(["🎁 Gratificaciones", "🏦 CTS"])

    with tab_grati:
        _render_tab_gratificaciones(empresa_id, empresa_nombre,
                                     regimen_empresa, fecha_acogimiento)
        _render_historial_gratificaciones(empresa_id, empresa_nombre)

    with tab_cts:
        _render_tab_cts(empresa_id, empresa_nombre,
                        regimen_empresa, fecha_acogimiento)
        _render_historial_cts(empresa_id)
