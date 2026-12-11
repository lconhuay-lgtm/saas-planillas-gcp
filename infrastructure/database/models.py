from sqlalchemy import Column, Integer, String, Float, Boolean, Date, ForeignKey, DateTime, UniqueConstraint, Text
from sqlalchemy.orm import relationship
from datetime import datetime
from infrastructure.database.connection import Base


# TABLA INTERMEDIA PARA PERMISOS DE USUARIOS POR EMPRESA (Control de Accesos SAP Style)
class UsuarioEmpresa(Base):
    __tablename__ = "usuario_empresa"
    usuario_id = Column(Integer, ForeignKey("usuarios.id", ondelete="CASCADE"), primary_key=True)
    empresa_id = Column(Integer, ForeignKey("empresas.id", ondelete="CASCADE"), primary_key=True)
    fecha_asignacion = Column(DateTime, default=datetime.now)

# 0. TABLA MAESTRA DE USUARIOS (Seguridad Centralizada)
class Usuario(Base):
    __tablename__ = "usuarios"

    id               = Column(Integer, primary_key=True, index=True)
    username         = Column(String(50), unique=True, nullable=False, index=True)
    # PBKDF2 con sal (ver infrastructure/services/seguridad.py); los SHA-256 antiguos
    # de 64 caracteres se migran solos en el primer login exitoso.
    password_hash    = Column(String(255), nullable=False)
    debe_cambiar_password = Column(Boolean, default=False, server_default='false')
    intentos_fallidos = Column(Integer, default=0, server_default='0')
    bloqueado_hasta  = Column(DateTime, nullable=True)
    rol              = Column(String(20), nullable=False)   # admin | supervisor | analista | consulta
    nombre_completo  = Column(String(100), nullable=True)
    email            = Column(String(100), nullable=True)
    activo           = Column(Boolean, default=True)
    acceso_total     = Column(Boolean, default=False)       # Bypass de seguridad multi-empresa
    modulos_restringidos = Column(Text, default='[]')       # JSON con lista de módulos bloqueados
    ultimo_login     = Column(DateTime, nullable=True)
    fecha_registro   = Column(DateTime, default=datetime.now)

    # Relación jerárquica con empresas (Control de Perímetros)
    empresas_asignadas = relationship("Empresa", secondary="usuario_empresa", backref="usuarios_autorizados")


# 1. TABLA MAESTRA DE EMPRESAS
class Empresa(Base):
    __tablename__ = "empresas"

    id = Column(Integer, primary_key=True, index=True)
    ruc = Column(String(11), unique=True, index=True, nullable=False)
    razon_social = Column(String(200), nullable=False)

    # --- DATOS CORPORATIVOS ---
    domicilio = Column(String(300))
    representante_legal = Column(String(200))
    correo_electronico = Column(String(100))
    cuenta_cargo_bcp = Column(String(20)) # Para Telecrédito

    # --- RÉGIMEN LABORAL ---
    regimen_laboral = Column(String(100), nullable=False, default="Régimen General")
    fecha_acogimiento = Column(Date, nullable=True)

    # --- JORNADA LABORAL ---
    horas_jornada_diaria = Column(Float, default=8.0)

    # --- POLÍTICAS DE PROYECCIÓN ---
    factor_proyeccion_grati = Column(Float, nullable=True)

    # --- PREFERENCIAS DE REPORTES ---
    # 'CLASICO' (columna única "Otros Dsctos") o 'DETALLADO' (Préstamos/Adelantos,
    # Faltas y Tardanzas, Otros Descuentos en columnas separadas). Solo afecta
    # presentación del PDF de Tesorería — no altera ningún cálculo de planilla.
    formato_reporte_tesoreria = Column(String(20), default='CLASICO', nullable=False, server_default='CLASICO')

    # --- EPS (Ley 26790) ---
    # Interruptor maestro: si está en False, el checkbox "Afecto a EPS" de Maestro de
    # Personal se oculta para esta empresa (evita marcar EPS por error sin contrato vigente).
    usa_eps = Column(Boolean, default=False, server_default='false')

    fecha_registro = Column(DateTime, default=datetime.now)

    # Relaciones
    # foreign_keys explícito: Trabajador tiene DOS FK hacia empresas.id (empresa_id y
    # empresa_destino_id, esta última para Traslado de Personal) — sin esto, SQLAlchemy
    # no puede determinar solo cuál usar para esta relación.
    trabajadores = relationship(
        "Trabajador", back_populates="empresa", cascade="all, delete-orphan",
        foreign_keys="Trabajador.empresa_id",
    )
    conceptos = relationship("Concepto", back_populates="empresa", cascade="all, delete-orphan")


# 2. TABLA MAESTRA DE TRABAJADORES
class Trabajador(Base):
    __tablename__ = "trabajadores"
    
    id = Column(Integer, primary_key=True, index=True)
    empresa_id = Column(Integer, ForeignKey("empresas.id"), nullable=False)
    
    # Datos Personales
    tipo_doc = Column(String(20))    # 01=DNI, 04=CE, 07=Pasaporte
    tipo_documento = Column(String(2), default='01', server_default='01') # NUEVA COLUMNA PARA PLAME
    num_doc = Column(String(20), index=True, nullable=False)
    # Nombre completo (campo original — mantener para compat. con registros existentes)
    nombres = Column(String(200), nullable=False)
    # Campos separados para PLAME / AFPnet
    apellido_paterno = Column(String(100), nullable=True)
    apellido_materno = Column(String(100), nullable=True)
    fecha_nac = Column(Date)
    correo_electronico = Column(String(100), nullable=True)
    
    # Datos Laborales
    cargo = Column(String(100))
    fecha_ingreso = Column(Date)
    fecha_cese = Column(Date, nullable=True)
    situacion = Column(String(50), default="ACTIVO")
    # Motivo del cese (ej. "TRASLADO") — NULL/vacío para el cese manual de siempre
    # (renuncia, despido, etc.), que no cambia de comportamiento.
    motivo_cese = Column(String(20), nullable=True)
    # Traslado de Personal entre empresas del mismo grupo económico: la empresa de
    # ORIGEN guarda a qué empresa se fue (empresa_destino_id); el registro NUEVO creado
    # en la empresa de DESTINO guarda de qué trabajador viene (trabajador_origen_id).
    # Es solo trazabilidad/nota — NO afecta ningún cálculo de vacaciones/CTS/gratificación/
    # 5ta, que siempre empiezan de cero en la empresa destino (decisión explícita del usuario).
    empresa_destino_id = Column(Integer, ForeignKey("empresas.id"), nullable=True)
    trabajador_origen_id = Column(Integer, ForeignKey("trabajadores.id"), nullable=True)
    sueldo_base = Column(Float, nullable=False)
    # Tipo de contratación: 'PLANILLA' (5ta Cat.) o 'LOCADOR' (4ta Cat.)
    tipo_contrato = Column(String(20), default='PLANILLA', nullable=False, server_default='PLANILLA')
    dias_vacaciones_anuales = Column(Integer, default=30)
    
    # Datos Bancarios
    banco = Column(String(100))
    cuenta_bancaria = Column(String(100))
    cci = Column(String(20))
    # Suspensión de retenciones 4ta categoría (locadores con constancia SUNAT)
    tiene_suspension_4ta = Column(Boolean, default=False, server_default='false')
    
    # Datos Previsionales y Seguros
    asig_fam = Column(Boolean, default=False)
    eps = Column(Boolean, default=False)
    # Descuento fijo mensual al trabajador por EPS (S/) — política propia de cada
    # empresa, independiente del crédito patronal contra EsSalud. Solo aplica si
    # eps=True. 0.0 = la empresa no le descuenta nada al trabajador por este concepto.
    monto_eps_trabajador = Column(Float, default=0.0, server_default='0')
    sistema_pension = Column(String(50))
    comision_afp = Column(String(50))
    cuspp = Column(String(50))
    # Seguro de salud: "ESSALUD" (9%) o "SIS" (S/15.00 fijo, solo Micro Empresa)
    seguro_social = Column(String(20), default="ESSALUD", nullable=False, server_default="ESSALUD")

    # Seguros a cargo del empleador (Vida Ley y SCTR) — cada trabajador se marca por
    # separado. El MONTO no vive aquí: se digita cada mes en Ingreso de Asistencias
    # (VariablesMes.conceptos_json). La entidad define el código PLAME
    # (ver core/domain/seguros_empleador.py).
    seg_vida_ley = Column(Boolean, default=False, server_default='false')
    seg_sctr_salud = Column(Boolean, default=False, server_default='false')
    sctr_salud_entidad = Column(String(20), nullable=True)      # EPS | ESSALUD
    seg_sctr_pension = Column(Boolean, default=False, server_default='false')
    sctr_pension_entidad = Column(String(20), nullable=True)    # ASEGURADORA | ONP

    # Relación Inversa
    empresa = relationship("Empresa", back_populates="trabajadores", foreign_keys=[empresa_id])
    vacaciones = relationship("RegistroVacaciones", backref="trabajador", cascade="all, delete-orphan")


# 3. TABLA DE CONCEPTOS REMUNERATIVOS (Ingresos y Descuentos)
class Concepto(Base):
    __tablename__ = "conceptos"
    
    id = Column(Integer, primary_key=True, index=True)
    empresa_id = Column(Integer, ForeignKey("empresas.id"), nullable=False)
    
    nombre = Column(String(100), nullable=False)
    tipo = Column(String(20), nullable=False)          # "INGRESO" o "DESCUENTO"
    codigo_sunat = Column(String(4), nullable=True)    # Código Tabla 22 PLAME (ej: "0121")

    # Afectaciones Tributarias
    afecto_afp = Column(Boolean, default=False)
    afecto_5ta = Column(Boolean, default=False)
    afecto_essalud = Column(Boolean, default=False)
    computable_cts = Column(Boolean, default=False)
    computable_grati = Column(Boolean, default=False)
    prorrateable_por_asistencia = Column(Boolean, default=False)

    # Etiqueta de reporte (NO afecta ningún cálculo tributario/de bases imponibles —
    # esas siguen dependiendo únicamente de los flags "afecto_*"/"computable_*" de arriba).
    # Marca ingresos como Movilidad o Alimentación que la empresa considera no remunerativos,
    # para identificarlos en reportes (ej. Reporte de Tesorería).
    no_remunerativo = Column(Boolean, default=False, server_default='false')

    # Clasificación para la PROYECCIÓN de renta de 5ta categoría (no afecta el cálculo del
    # mes en curso, solo cómo se proyectan los meses restantes del año): True = el motor
    # asume que este monto se repetirá cada mes restante (ej. sueldo, bono mensual fijo).
    # False = pago único/esporádico (ej. bono especial no recurrente) — se suma solo en el
    # mes que se paga, sin multiplicarlo por los meses que faltan del año.
    es_recurrente = Column(Boolean, default=True, server_default='true')

    # Cuenta contable para el Asiento de Planilla (Excel de importación a SISCONT).
    # NULL/vacío = el generador del asiento se detiene y avisa que falta configurarla.
    cuenta_contable = Column(String(20), nullable=True)

    # Relación Inversa
    empresa = relationship("Empresa", back_populates="conceptos")

class ParametroLegal(Base):
    __tablename__ = "parametros_legales"
    
    id = Column(Integer, primary_key=True, index=True)
    empresa_id = Column(Integer, ForeignKey("empresas.id"), nullable=False)
    periodo_key = Column(String(10), nullable=False) # Formato "01-2026"
    
    # Tasas Generales
    rmv = Column(Float)
    uit = Column(Float)
    tasa_essalud = Column(Float)
    tasa_eps = Column(Float)
    tasa_onp = Column(Float)
    tope_afp = Column(Float)

    # AFP HABITAT
    h_ap = Column(Float); h_pr = Column(Float); h_fl = Column(Float); h_mx = Column(Float)
    # AFP INTEGRA
    i_ap = Column(Float); i_pr = Column(Float); i_fl = Column(Float); i_mx = Column(Float)
    # AFP PRIMA
    p_ap = Column(Float); p_pr = Column(Float); p_fl = Column(Float); p_mx = Column(Float)
    # AFP PROFUTURO
    pr_ap = Column(Float); pr_pr = Column(Float); pr_fl = Column(Float); pr_mx = Column(Float)

    # Retención 4ta Categoría (Locadores de Servicio)
    tasa_4ta  = Column(Float, default=8.0)     # Porcentaje de retención (8 % por ley)
    tope_4ta  = Column(Float, default=1500.0)  # Monto mínimo para aplicar retención

    # Límite de edad para cobro de Prima de Seguro AFP
    edad_maxima_prima_afp = Column(Integer, default=65)

    fecha_registro = Column(DateTime, default=datetime.now)


# 5. TABLA DE VARIABLES MENSUALES (Asistencias, HE, Conceptos Variables)
class VariablesMes(Base):
    """
    Almacena las variables de nómina de cada trabajador por periodo.
    Reemplaza el session_state['variables_por_periodo'] para persistencia real.
    Los conceptos dinámicos (bonos, descuentos manuales) se almacenan como JSON.
    """
    __tablename__ = "variables_mes"
    __table_args__ = (
        UniqueConstraint('empresa_id', 'trabajador_id', 'periodo_key', name='uq_variable_mes'),
    )

    id = Column(Integer, primary_key=True, index=True)
    empresa_id = Column(Integer, ForeignKey("empresas.id"), nullable=False)
    trabajador_id = Column(Integer, ForeignKey("trabajadores.id"), nullable=False)
    periodo_key = Column(String(10), nullable=False)  # Formato "MM-YYYY", ej: "02-2026"

    # Campos fijos de tiempo
    dias_faltados = Column(Integer, default=0)         # Legado — usar suspensiones_json
    min_tardanza = Column(Integer, default=0)
    hrs_extras_25 = Column(Float, default=0.0)
    hrs_extras_35 = Column(Float, default=0.0)

    # Suspensiones por tipo SUNAT Tabla 21: {"07": 2, "20": 3}
    suspensiones_json = Column(Text, default='{}')

    # Montos de conceptos dinámicos: {"BONO DE RIESGO": 500.0, "GRATIFICACION (JUL/DIC)": 3000.0}
    conceptos_json = Column(Text, default='{}')

    # Días sin prestar servicios para locadores (4ta categoría)
    dias_descuento_locador = Column(Integer, default=0)

    # Notas manuales de gestión (SAP/Oracle style)
    notas_gestion = Column(Text, default='')

    fecha_registro = Column(DateTime, default=datetime.now)

    # Relaciones
    trabajador = relationship("Trabajador", backref="variables_mes")
    empresa = relationship("Empresa", backref="variables_mes")


# 6. TABLA DE PLANILLAS CALCULADAS (Resultado Mensual Cerrado)
class PlanillaMensual(Base):
    """
    Guarda el resultado completo del cálculo de planilla de un periodo.
    Reemplaza el session_state['res_planilla'] para persistencia real.
    El resultado se almacena como JSON para recuperación exacta entre sesiones.
    """
    __tablename__ = "planillas_mensuales"
    __table_args__ = (
        UniqueConstraint('empresa_id', 'periodo_key', name='uq_planilla_mes'),
    )

    id = Column(Integer, primary_key=True, index=True)
    empresa_id = Column(Integer, ForeignKey("empresas.id"), nullable=False)
    periodo_key = Column(String(10), nullable=False)  # Formato "MM-YYYY"
    fecha_calculo = Column(DateTime, default=datetime.now)

    # DataFrame completo de resultados serializado como JSON
    resultado_json = Column(Text, nullable=False)
    # Datos de auditoría por trabajador (desglose detallado)
    auditoria_json = Column(Text, nullable=False)
    # NUEVO: Resultados calculados de locadores (snapshot)
    honorarios_json = Column(Text, default='[]')

    # Cierre de planilla
    estado      = Column(String(10), default="ABIERTA")   # ABIERTA | CERRADA
    cerrada_por = Column(String(100), nullable=True)
    fecha_cierre = Column(DateTime, nullable=True)

    # Autorización obligatoria de envío de boletas (solo aplica a partir de 07-2026)
    boletas_autorizado          = Column(Boolean, default=False, server_default='false')
    boletas_autorizado_por      = Column(String(100), nullable=True)
    boletas_fecha_autorizacion  = Column(DateTime, nullable=True)

    empresa = relationship("Empresa", backref="planillas")


# 7. TABLA DE PRÉSTAMOS / DESCUENTOS PROGRAMADOS
class Prestamo(Base):
    __tablename__ = "prestamos"

    id              = Column(Integer, primary_key=True, index=True)
    empresa_id      = Column(Integer, ForeignKey("empresas.id"), nullable=False)
    trabajador_id   = Column(Integer, ForeignKey("trabajadores.id"), nullable=False)
    concepto        = Column(String(100), default="Préstamo Personal")
    monto_total     = Column(Float, nullable=False)
    numero_cuotas   = Column(Integer, nullable=False)
    fecha_otorgamiento = Column(Date, default=datetime.now)
    estado          = Column(String(20), default="ACTIVO")   # ACTIVO | CANCELADO

    trabajador = relationship("Trabajador", backref="prestamos")
    cuotas     = relationship("CuotaPrestamo", back_populates="prestamo",
                              cascade="all, delete-orphan")


class CuotaPrestamo(Base):
    __tablename__ = "cuotas_prestamo"

    id           = Column(Integer, primary_key=True, index=True)
    prestamo_id  = Column(Integer, ForeignKey("prestamos.id"), nullable=False)
    numero_cuota = Column(Integer, nullable=False)
    periodo_key  = Column(String(10), nullable=False)   # Formato MM-YYYY
    monto        = Column(Float, nullable=False)
    estado       = Column(String(20), default="PENDIENTE")  # PENDIENTE | PAGADA

    prestamo = relationship("Prestamo", back_populates="cuotas")


# 8. TABLA DE KARDEX DE VACACIONES
class RegistroVacaciones(Base):
    __tablename__ = "registro_vacaciones"

    id = Column(Integer, primary_key=True, index=True)
    trabajador_id = Column(Integer, ForeignKey("trabajadores.id"), nullable=False)
    
    # Rango de fechas
    fecha_inicio = Column(Date, nullable=False)
    fecha_fin = Column(Date, nullable=False)
    
    # Consumo
    dias_gozados = Column(Integer, default=0)
    dias_vendidos = Column(Integer, default=0)
    
    # Control
    periodo_origen = Column(String(50), nullable=True) # Ej: '2024-2025'
    estado = Column(String(20), default="APROBADO")    # APROBADO | ANULADO
    observaciones = Column(Text, nullable=True)
    
    # Auditoría
    fecha_registro = Column(DateTime, default=datetime.now)

# 9. TABLA DE DEPÓSITOS DE CTS
class DepositoCTS(Base):
    __tablename__ = 'depositos_cts'
    __table_args__ = (
        UniqueConstraint('empresa_id', 'trabajador_id', 'periodo_key_deposito', name='uq_deposito_cts'),
    )

    id                   = Column(Integer, primary_key=True, index=True)
    empresa_id           = Column(Integer, ForeignKey('empresas.id'), nullable=False)
    trabajador_id        = Column(Integer, ForeignKey('trabajadores.id'), nullable=False)
    periodo_label        = Column(String(30))          # "NOV 2025 – ABR 2026"
    periodo_key_deposito = Column(String(10))          # "05-2026" (mes de depósito)
    base_computable      = Column(Float, default=0.0)
    sexto_grati          = Column(Float, default=0.0)  # 1/6 de grati aplicada en la base
    meses_computados     = Column(Float, default=0.0)
    factor               = Column(Float, default=1.0)
    monto                = Column(Float, default=0.0)
    estado               = Column(String(20), default='PENDIENTE')  # PENDIENTE | DEPOSITADO
    fecha_deposito       = Column(Date, nullable=True)
    banco_cts            = Column(String(100), nullable=True)
    cuenta_cts           = Column(String(100), nullable=True)
    # Fila completa del cálculo (sueldo, asignación, grati de referencia, etc.) para poder
    # reimprimir la liquidación sin recalcular. Nulo en depósitos registrados antes de este campo.
    detalle_json         = Column(Text, nullable=True)
    fecha_registro       = Column(DateTime, default=datetime.now)

    empresa    = relationship('Empresa')
    trabajador = relationship('Trabajador', backref='depositos_cts')


class LogEnvioBoleta(Base):
    __tablename__ = "log_envio_boletas"
    id = Column(Integer, primary_key=True, index=True)
    empresa_id = Column(Integer, ForeignKey("empresas.id"), nullable=False)
    trabajador_id = Column(Integer, ForeignKey("trabajadores.id"), nullable=False)
    periodo_key = Column(String(10), nullable=False)
    correo_destino = Column(String(100), nullable=False)
    estado = Column(String(20), default="ENVIADO") # ENVIADO | ERROR
    mensaje_error = Column(Text, nullable=True)
    fecha_envio = Column(DateTime, default=datetime.now)


# 10. CUENTAS CONTABLES FIJAS PARA EL ASIENTO DE PLANILLA (una fila por empresa)
class ConfiguracionContable(Base):
    """
    Cuentas contables "de sistema" (no son Conceptos configurables) usadas para armar
    el Excel de importación del asiento de planilla a SISCONT. Los conceptos dinámicos
    (Sueldo Base, Asignación Familiar, y cualquier concepto propio de la empresa) usan
    en cambio Concepto.cuenta_contable.
    """
    __tablename__ = "configuracion_contable"

    id = Column(Integer, primary_key=True, index=True)
    empresa_id = Column(Integer, ForeignKey("empresas.id"), nullable=False, unique=True)

    cuenta_horas_extra_25 = Column(String(20), nullable=True)
    cuenta_horas_extra_35 = Column(String(20), nullable=True)
    cuenta_descanso_vacacional = Column(String(20), nullable=True)
    cuenta_descanso_medico = Column(String(20), nullable=True)
    cuenta_licencia_goce = Column(String(20), nullable=True)

    cuenta_essalud_gasto = Column(String(20), nullable=True)
    cuenta_essalud_pasivo = Column(String(20), nullable=True)

    cuenta_onp = Column(String(20), nullable=True)
    cuenta_afp_habitat = Column(String(20), nullable=True)
    cuenta_afp_integra = Column(String(20), nullable=True)
    cuenta_afp_prima = Column(String(20), nullable=True)
    cuenta_afp_profuturo = Column(String(20), nullable=True)

    cuenta_retencion_5ta = Column(String(20), nullable=True)
    cuenta_remuneraciones_por_pagar = Column(String(20), nullable=True)
    cuenta_prestamos_personal = Column(String(20), nullable=True)
    # Cuenta por pagar a la EPS privada (Ley 26790) — recibe el descuento EPS del
    # trabajador. NO recibe el crédito patronal (ver nota en generador_asiento_contable.py).
    cuenta_eps_por_pagar = Column(String(20), nullable=True)

    # Asiento de Liquidación por Cese — CTS y Gratificación nunca se contabilizaron antes
    # (julio/diciembre siempre estuvieron excluidos del asiento de planilla), por eso no
    # reusan ninguna cuenta existente. Vacaciones truncas SÍ reusa cuenta_descanso_vacacional
    # (mismo tipo de gasto que el descanso vacacional regular). Retención 5ta, préstamos y
    # sueldo proporcional del mes de cese reusan sus cuentas ya existentes.
    cuenta_cts_gasto = Column(String(20), nullable=True)
    cuenta_cts_por_pagar = Column(String(20), nullable=True)
    cuenta_gratificacion_gasto = Column(String(20), nullable=True)
    cuenta_gratificacion_por_pagar = Column(String(20), nullable=True)
    cuenta_vacaciones_por_pagar = Column(String(20), nullable=True)
    # Bono por Cese — nunca contabilizado antes, cuentas propias (EsSalud sobre
    # vacaciones truncas SÍ reusa cuenta_essalud_gasto/cuenta_essalud_pasivo de arriba).
    cuenta_bono_cese_gasto = Column(String(20), nullable=True)
    cuenta_bono_cese_por_pagar = Column(String(20), nullable=True)

    # Seguros a cargo del empleador (Vida Ley y SCTR): gasto (débito) y por pagar a la
    # aseguradora/EPS/ONP (crédito). Solo se exigen si algún trabajador tiene aporte ese mes.
    cuenta_vida_ley_gasto = Column(String(20), nullable=True)
    cuenta_vida_ley_pasivo = Column(String(20), nullable=True)
    cuenta_sctr_salud_gasto = Column(String(20), nullable=True)
    cuenta_sctr_salud_pasivo = Column(String(20), nullable=True)
    cuenta_sctr_pension_gasto = Column(String(20), nullable=True)
    cuenta_sctr_pension_pasivo = Column(String(20), nullable=True)

    fecha_actualizacion = Column(DateTime, default=datetime.now, onupdate=datetime.now)

    empresa = relationship("Empresa")


class ProvisionGratificacion(Base):
    """
    Libro de provisiones de gratificación (+ bono extraordinario): una fila por trabajador
    y por mes provisionado, con lo que EFECTIVAMENTE se contabilizó en el asiento de
    provisión de ese mes. Es la fuente de verdad de "lo ya registrado": el asiento de
    julio/diciembre (pago) y el de la liquidación por cese descuentan de aquí, para no
    reconocer dos veces el mismo gasto.

    monto_grati / monto_bono son el DELTA contabilizado ese mes (pueden ser negativos si
    hubo que reversar); el acumulado del semestre es la suma de los meses.
    """
    __tablename__ = "provisiones_gratificacion"
    __table_args__ = (
        UniqueConstraint('empresa_id', 'trabajador_id', 'periodo_key', name='uq_provision_grati'),
    )

    id = Column(Integer, primary_key=True, index=True)
    empresa_id = Column(Integer, ForeignKey("empresas.id"), nullable=False, index=True)
    trabajador_id = Column(Integer, ForeignKey("trabajadores.id"), nullable=False, index=True)
    periodo_key = Column(String(10), nullable=False)      # mes provisionado, "MM-YYYY"
    semestre = Column(String(20), nullable=False)         # "ENE-JUN-2026" / "JUL-DIC-2026"
    monto_grati = Column(Float, default=0.0)
    monto_bono = Column(Float, default=0.0)
    base_computable = Column(Float, default=0.0)          # snapshot, para auditar
    meses_computados = Column(Integer, default=0)         # meses completos acumulados al cierre del mes
    fecha_generacion = Column(DateTime, default=datetime.now)
    generado_por = Column(String(100), nullable=True)

    trabajador = relationship("Trabajador")


class ProvisionVacaciones(Base):
    """
    Libro de provisiones de vacaciones: el SALDO CONTABLE del pasivo "Vacaciones por pagar"
    de cada trabajador al cierre de cada mes provisionado. A diferencia de la gratificación
    (que se paga y se cancela en bloque cada semestre), las vacaciones se van consumiendo al
    gozarse, por eso aquí lo que importa es el saldo vigente:

        saldo(M) = valor de los días de vacaciones devengados y aún no gozados al cierre de M
        provisión(M) = saldo(M) − (saldo(M−1) − cancelado(M))

    `cancelado` es el pago de vacaciones gozadas del mes que se absorbe contra el pasivo (no es
    gasto otra vez). El asiento de planilla y el de liquidación leen de aquí lo ya registrado.
    """
    __tablename__ = "provisiones_vacaciones"
    __table_args__ = (
        UniqueConstraint('empresa_id', 'trabajador_id', 'periodo_key', name='uq_provision_vac'),
    )

    id = Column(Integer, primary_key=True, index=True)
    empresa_id = Column(Integer, ForeignKey("empresas.id"), nullable=False, index=True)
    trabajador_id = Column(Integer, ForeignKey("trabajadores.id"), nullable=False, index=True)
    periodo_key = Column(String(10), nullable=False)       # mes provisionado, "MM-YYYY"
    dias_saldo = Column(Float, default=0.0)                # días devengados no gozados al cierre del mes
    remuneracion_diaria = Column(Float, default=0.0)       # sueldo / 30 con el que se valorizó
    cancelado = Column(Float, default=0.0)                 # vacaciones gozadas del mes contra el pasivo
    monto_provision = Column(Float, default=0.0)           # delta contabilizado ese mes (puede ser negativo)
    saldo = Column(Float, default=0.0)                     # saldo contable del pasivo al cierre del mes
    fecha_generacion = Column(DateTime, default=datetime.now)
    generado_por = Column(String(100), nullable=True)

    trabajador = relationship("Trabajador")


class ProvisionCTS(Base):
    """
    Libro de provisiones de CTS: una fila por trabajador, mes provisionado y periodo CTS.

    `monto` es el DELTA contabilizado (puede ser negativo). El acumulado de un periodo CTS
    (p. ej. "MAY-OCT-2026", donde el año es el del depósito) es la suma de sus filas:
      - tipo PROVISION: el avance mensual = CTS "al corte" (lo que se pagaría si cesara ese mes)
        menos lo ya provisionado.
      - tipo AJUSTE: en mayo/noviembre, la diferencia entre lo provisionado y el depósito REAL
        (DepositoCTS), para que el pasivo quede exactamente en lo depositado.
    El asiento de la liquidación por cese descuenta de aquí lo ya provisionado del periodo.
    """
    __tablename__ = "provisiones_cts"
    __table_args__ = (
        UniqueConstraint('empresa_id', 'trabajador_id', 'periodo_key', 'periodo_cts', name='uq_provision_cts'),
    )

    id = Column(Integer, primary_key=True, index=True)
    empresa_id = Column(Integer, ForeignKey("empresas.id"), nullable=False, index=True)
    trabajador_id = Column(Integer, ForeignKey("trabajadores.id"), nullable=False, index=True)
    periodo_key = Column(String(10), nullable=False)       # mes en que se contabilizó, "MM-YYYY"
    periodo_cts = Column(String(20), nullable=False)       # "NOV-ABR-2027" / "MAY-OCT-2026" (año del depósito)
    tipo = Column(String(10), default="PROVISION")         # PROVISION | AJUSTE
    monto = Column(Float, default=0.0)
    base_cts = Column(Float, default=0.0)                  # snapshot, para auditar
    meses_computados = Column(Integer, default=0)
    fecha_generacion = Column(DateTime, default=datetime.now)
    generado_por = Column(String(100), nullable=True)

    trabajador = relationship("Trabajador")


class VoucherAsiento(Base):
    """
    Número de voucher (Num.Voucher del asiento SISCONT) asignado a cada asiento generado, por empresa
    y mes contable. `clave` identifica el tipo de asiento (PLANILLA, PROV-GRATI, PROV-VAC, PROV-CTS,
    LIQ-{id}); regenerar un asiento conserva su número. Ver core/use_cases/numeracion_vouchers.py.
    """
    __tablename__ = "vouchers_asiento"
    __table_args__ = (
        UniqueConstraint('empresa_id', 'periodo_key', 'clave', name='uq_voucher_clave'),
        UniqueConstraint('empresa_id', 'periodo_key', 'num_voucher', name='uq_voucher_numero'),
    )

    id = Column(Integer, primary_key=True, index=True)
    empresa_id = Column(Integer, ForeignKey("empresas.id"), nullable=False, index=True)
    periodo_key = Column(String(10), nullable=False)       # mes contable del asiento, "MM-YYYY"
    clave = Column(String(30), nullable=False)
    num_voucher = Column(Integer, nullable=False)
    fecha_asignacion = Column(DateTime, default=datetime.now)


class LiquidacionCese(Base):
    """
    Liquidación de Beneficios Sociales por cese — un DOCUMENTO persistido (no un
    cálculo de pantalla que desaparece). Guarda snapshot de los datos usados al
    momento del cálculo, cada componente por separado, y el estado del workflow
    de aprobación (BORRADOR -> APROBADA -> PAGADA).
    """
    __tablename__ = "liquidaciones_cese"

    id = Column(Integer, primary_key=True, index=True)
    empresa_id = Column(Integer, ForeignKey("empresas.id"), nullable=False)
    trabajador_id = Column(Integer, ForeignKey("trabajadores.id"), nullable=False)

    fecha_generacion = Column(DateTime, default=datetime.now)
    generado_por = Column(String(100), nullable=True)

    # Snapshot de los datos usados (para auditoría, aunque el trabajador cambie después)
    fecha_ingreso_snapshot = Column(Date, nullable=False)
    fecha_cese_snapshot = Column(Date, nullable=False)
    sueldo_base_snapshot = Column(Float, nullable=False)

    # Sueldo proporcional del mes de cese — NO incluido por defecto porque ya lo paga
    # la planilla regular de ese mes; el checkbox existe solo para la empresa que NO
    # corre planilla regular en el mes de cese (evita el riesgo de pago duplicado).
    incluye_sueldo_mes_cese = Column(Boolean, default=False, server_default='false')
    monto_sueldo_proporcional = Column(Float, default=0.0)
    dias_laborados_mes_cese = Column(Integer, default=0)

    dias_vacaciones_pendientes = Column(Float, default=0.0)
    monto_vacaciones_truncas = Column(Float, default=0.0)
    # Desglose del cálculo de vacaciones (dozavos y treintavos, D.S. 012-92-TR Art. 23)
    # para que el PDF muestre la base imponible completa, no solo el resultado final.
    vac_devengados = Column(Float, default=0.0)      # total acumulado desde el ingreso (bruto)
    vac_consumidos = Column(Float, default=0.0)      # ya gozado/vendido, descontado del devengado
    vac_meses_completos = Column(Integer, default=0)
    vac_dias_sueltos = Column(Float, default=0.0)

    periodo_grati_ref = Column(String(20), nullable=True)   # ej. "JUL-DIC 2026"
    meses_grati = Column(Integer, default=0)
    monto_grati_trunca = Column(Float, default=0.0)
    monto_bono_9 = Column(Float, default=0.0)
    # Gratificación ORDINARIA del semestre anterior que seguía sin cargar cuando el cese ocurre en
    # julio (ENE-JUN) o enero (JUL-DIC del año anterior): se incluye solo si el usuario lo confirma al liquidar. Es una deuda
    # distinta de la trunca (otro semestre, otro código PLAME: 0301 / 0302).
    monto_grati_anterior = Column(Float, default=0.0)
    monto_bono_anterior = Column(Float, default=0.0)
    periodo_grati_anterior_ref = Column(String(20), nullable=True)   # ej. "ENE-JUN 2026" o "JUL-DIC 2026"
    # Base computable y periodo EFECTIVAMENTE laborado de la gratificación trunca —
    # para mostrar en el PDF qué meses exactos corresponden y sobre qué base.
    grati_base_computable = Column(Float, default=0.0)
    grati_factor = Column(Float, default=0.0)
    grati_fecha_efectivo_ini = Column(Date, nullable=True)
    grati_fecha_efectivo_fin = Column(Date, nullable=True)

    periodo_cts_ref = Column(String(20), nullable=True)     # ej. "MAY-OCT 2026"
    meses_cts = Column(Integer, default=0)
    base_cts = Column(Float, default=0.0)
    monto_cts_trunca = Column(Float, default=0.0)
    fecha_ultimo_deposito_cts = Column(Date, nullable=True)  # de dónde se tomó (DepositoCTS real)
    # Desglose de la base CTS y del periodo EFECTIVAMENTE laborado — para mostrar en
    # el PDF exactamente qué meses/días cubre el depósito truncado.
    cts_remuneracion_base = Column(Float, default=0.0)  # sueldo + asig. familiar (sin el sexto)
    cts_factor = Column(Float, default=0.0)
    cts_dias_sueltos = Column(Integer, default=0)
    cts_fecha_efectivo_ini = Column(Date, nullable=True)
    cts_fecha_efectivo_fin = Column(Date, nullable=True)

    # Gratificación ORDINARIA (no la trunca) usada para el "sexto" de la base de CTS —
    # la del semestre que cae dentro del periodo CTS (julio en MAY-OCT, diciembre en
    # NOV-ABR). "fuente": planilla (detectada) | estimado | manual (corregida a mano).
    grati_referencia_cts = Column(Float, default=0.0)
    grati_referencia_cts_fuente = Column(String(20), nullable=True)
    grati_referencia_cts_periodo = Column(String(10), nullable=True)

    monto_prestamos_pendientes = Column(Float, default=0.0)
    monto_retencion_5ta = Column(Float, default=0.0)

    # AFP/ONP sobre vacaciones truncas (y sueldo proporcional si se incluyó) — SÍ son
    # remuneración computable para pensión, a diferencia de CTS (exonerada) y
    # gratificación (exonerada por Ley 30334). sistema_pension_snapshot queda guardado
    # para que el Asiento Contable sepa a qué cuenta (ONP o la AFP que corresponda)
    # acreditar, aunque el trabajador cambie de sistema después.
    sistema_pension_snapshot = Column(String(50), nullable=True)
    monto_pension_afp_onp = Column(Float, default=0.0)

    # Desglose de la tríada AFP (aporte/prima/comisión) — monto_pension_afp_onp ya
    # trae el total, pero el PLAME (.rem) exige declarar cada componente por separado
    # (códigos 0608/0606/0601). Queda en 0 si el trabajador está en ONP.
    monto_aporte_afp = Column(Float, default=0.0)
    monto_prima_afp = Column(Float, default=0.0)
    monto_comision_afp = Column(Float, default=0.0)

    # EsSalud patronal sobre vacaciones truncas — código SUNAT 0114, también afecto a
    # EsSalud (a diferencia de CTS y gratificación). No afecta el neto del trabajador
    # (es gasto/pasivo de la empresa), solo se guarda para el Asiento Contable.
    monto_essalud_vacaciones = Column(Float, default=0.0)

    # Bono/Incentivo por Cese — código SUNAT 0906, monto libre pactado con el
    # trabajador. Completamente exento (no afecto AFP/ONP, 5ta, ni EsSalud) según el
    # propio catálogo SUNAT — no requiere configurar nada más que el monto.
    monto_bono_cese = Column(Float, default=0.0)

    total_bruto = Column(Float, nullable=False)
    total_neto = Column(Float, nullable=False)

    # Workflow de aprobación
    estado = Column(String(20), default="BORRADOR", server_default="BORRADOR")  # BORRADOR|APROBADA|PAGADA
    aprobado_por = Column(String(100), nullable=True)
    fecha_aprobacion = Column(DateTime, nullable=True)
    fecha_pago = Column(Date, nullable=True)

    observaciones = Column(Text, nullable=True)

    empresa = relationship("Empresa")
    trabajador = relationship("Trabajador", backref="liquidaciones")
