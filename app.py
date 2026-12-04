from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from html import escape
import unicodedata
import hashlib
import io
import os
import secrets
import sqlite3
import time
import pandas as pd
import plotly.express as px
import streamlit as st
import streamlit.components.v1 as components

st.set_page_config(
    page_title="Controle Financeiro",
    page_icon="💰",
    layout="wide"
)

# --- CONSTANTES E BANCO DE DADOS ---
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_FILE = os.path.join(BASE_DIR, "financas.db")
ANO = 2026
TIMEOUT_SESSAO = 300  # 5 minutos em segundos (300s)

MESES = [
    "Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho",
    "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro"
]

CATEGORIAS_TEMPLATE = [
    "Moradia (Aluguel / Condomínio)",
    "Energia Elétrica",
    "Água & Saneamento",
    "Internet & Celular",
    "Supermercado & Alimentação",
    "Transporte & Combustível",
    "Cartão de Crédito",
    "Assinaturas & Lazer"
]

def classificar_tipo_despesa(nome: str) -> str:
    n = unicodedata.normalize("NFKD", nome).encode("ASCII", "ignore").decode("ASCII").upper()
    if any(k in n for k in ["ALUGUEL", "CONDOMINIO", "MORADIA", "LUZ", "ENERGIA", "AGUA", "INTERNET", "ESCOLA", "FACULDADE", "LIVROS", "MATRICULA", "PARCELA", "CARRO", "ALARME", "IPVA", "SEGURO", "VAN"]):
        return "Essenciais / Fixos"
    elif any(k in n for k in ["SUPERMERCADO", "ALIMENTACAO", "COMBUSTIVEL", "TRANSPORTE", "CARTAO", "CARREFOUR", "MERCADO PAGO", "FARMACIA"]):
        return "Variáveis / Dia a Dia"
    else:
        return "Lazer & Estilo de Vida"

def get_connection():
    return sqlite3.connect(DB_FILE, check_same_thread=False)

def hash_senha(senha: str) -> str:
    salt = "financas_sec_salt_2026_"
    return hashlib.sha256((salt + senha).encode("utf-8")).hexdigest()

def init_db():
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS usuarios (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE NOT NULL,
        senha_hash TEXT NOT NULL,
        criado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS sessoes (
        token TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL,
        username TEXT NOT NULL,
        expira_em REAL NOT NULL
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS despesas (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL DEFAULT 1,
        categoria TEXT NOT NULL,
        mes TEXT NOT NULL,
        ano INTEGER NOT NULL,
        valor REAL NOT NULL,
        pago INTEGER DEFAULT 0,
        UNIQUE(user_id, categoria, mes, ano)
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS rendas (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL DEFAULT 1,
        mes TEXT NOT NULL,
        ano INTEGER NOT NULL,
        valor REAL NOT NULL,
        UNIQUE(user_id, mes, ano)
    )
    """)

    # Mantém a coluna antiga para compatibilidade e passa a calcular em centavos.
    for tabela in ("despesas", "rendas"):
        colunas = {
            row[1]
            for row in cursor.execute(f"PRAGMA table_info({tabela})").fetchall()
        }
        if "valor_centavos" not in colunas:
            cursor.execute(
                f"ALTER TABLE {tabela} ADD COLUMN valor_centavos INTEGER"
            )
        cursor.execute(
            f"UPDATE {tabela} "
            "SET valor_centavos = CAST(ROUND(valor * 100) AS INTEGER) "
            "WHERE valor_centavos IS NULL"
        )

    cursor.execute("DELETE FROM sessoes WHERE expira_em < ?", (time.time(),))
    conn.commit()
    conn.close()

init_db()

def para_centavos(valor: float) -> int:
    return int(
        (Decimal(str(valor)) * 100).quantize(
            Decimal("1"),
            rounding=ROUND_HALF_UP
        )
    )

# --- SESSÕES PERSISTENTES ---
if "mostrar_valores" not in st.session_state:
    st.session_state["mostrar_valores"] = False

def toggle_visibilidade():
    st.session_state["mostrar_valores"] = not st.session_state["mostrar_valores"]

def formatar_numero_br(valor: float) -> str:
    texto = f"{valor:,.2f}"
    return texto.replace(",", "__MILHAR__").replace(".", ",").replace("__MILHAR__", ".")

def formatar_moeda(valor: float) -> str:
    return f"R$ {formatar_numero_br(valor)}"

def formatar_valor(valor: float, delta: bool = False) -> str:
    if st.session_state["mostrar_valores"]:
        return formatar_moeda(valor) if not delta else formatar_numero_br(valor)
    return "R$ ••••••" if not delta else "••••••"

def sync_token_to_browser(token: str):
    js = f""
    components.html(js, height=0)

def clear_browser_token():
    js = ""
    components.html(js, height=0)

def auto_recuperar_sessao_mobile():
    js = ""
    components.html(js, height=0)

def criar_sessao(user_id: int, username: str):
    token = secrets.token_urlsafe(24)
    expira = time.time() + TIMEOUT_SESSAO
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "INSERT INTO sessoes (token, user_id, username, expira_em) "
        "VALUES (?, ?, ?, ?)",
        (token, user_id, username, expira)
    )
    conn.commit()
    conn.close()

    st.query_params["s"] = token
    st.session_state["user_id"] = user_id
    st.session_state["usuario_logado"] = username

    idx_mes = datetime.now().month - 1
    st.session_state["filtro_meses_mult"] = [MESES[idx_mes]]
    st.session_state["mostrar_valores"] = False
    sync_token_to_browser(token)

def encerrar_sessao():
    token = st.query_params.get("s")
    if token:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("DELETE FROM sessoes WHERE token = ?", (token,))
        conn.commit()
        conn.close()
        del st.query_params["s"]
    clear_browser_token()
    st.session_state.clear()
    st.session_state["mostrar_valores"] = False

def verificar_sessao():
    token = st.query_params.get("s")
    if not token:
        auto_recuperar_sessao_mobile()
        return None

    agora = time.time()
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT user_id, username, expira_em FROM sessoes WHERE token = ?",
        (token,)
    )
    row = cursor.fetchone()

    if row:
        user_id, username, expira_em = row
        if agora <= expira_em:
            novo_expira = agora + TIMEOUT_SESSAO
            cursor.execute(
                "UPDATE sessoes SET expira_em = ? WHERE token = ?",
                (novo_expira, token)
            )
            conn.commit()
            conn.close()
            st.session_state["user_id"] = user_id
            st.session_state["usuario_logado"] = username
            sync_token_to_browser(token)
            return user_id, username
        else:
            cursor.execute("DELETE FROM sessoes WHERE token = ?", (token,))
            conn.commit()

    conn.close()
    if "s" in st.query_params:
        del st.query_params["s"]
    clear_browser_token()
    st.session_state.clear()
    st.session_state["mostrar_valores"] = False
    return None

sessao_ativa = verificar_sessao()

# --- AUTENTICAÇÃO E GESTÃO DE USUÁRIO ---
def semear_dados_iniciais(user_id: int):
    conn = get_connection()
    cursor = conn.cursor()
    for m in MESES:
        cursor.execute("""
            INSERT OR IGNORE INTO rendas
                (user_id, mes, ano, valor, valor_centavos)
            VALUES (?, ?, ?, 0.0, 0)
        """, (user_id, m, ANO))
        for cat in CATEGORIAS_TEMPLATE:
            cursor.execute("""
                INSERT OR IGNORE INTO despesas
                    (user_id, categoria, mes, ano, valor, valor_centavos, pago)
                VALUES (?, ?, ?, ?, 0.0, 0, 0)
            """, (user_id, cat, m, ANO))
    conn.commit()
    conn.close()

def autenticar_usuario(username: str, senha: str):
    conn = get_connection()
    cursor = conn.cursor()
    h = hash_senha(senha)
    cursor.execute(
        "SELECT id, username FROM usuarios "
        "WHERE username = ? AND senha_hash = ?",
        (username, h)
    )
    user = cursor.fetchone()
    conn.close()
    return user

def alterar_senha_usuario(user_id: int, senha_atual: str, nova_senha: str):
    conn = get_connection()
    cursor = conn.cursor()
    h_atual = hash_senha(senha_atual)
    cursor.execute(
        "SELECT id FROM usuarios WHERE id = ? AND senha_hash = ?",
        (user_id, h_atual)
    )
    if not cursor.fetchone():
        conn.close()
        return False, "Senha atual incorreta."

    h_nova = hash_senha(nova_senha)
    cursor.execute(
        "UPDATE usuarios SET senha_hash = ? WHERE id = ?",
        (h_nova, user_id)
    )
    conn.commit()
    conn.close()
    return True, "Senha alterada com sucesso!"

def registrar_usuario(username: str, senha: str):
    conn = get_connection()
    cursor = conn.cursor()
    h = hash_senha(senha)
    try:
        cursor.execute(
            "INSERT INTO usuarios (username, senha_hash) VALUES (?, ?)",
            (username, h)
        )
        conn.commit()
        user_id = cursor.lastrowid
        conn.close()
        semear_dados_iniciais(user_id)
        return True, "Usuário cadastrado com sucesso!"
    except sqlite3.IntegrityError:
        conn.close()
        return False, "Este nome de usuário já está em uso. Escolha outro."

def render_auth_page():
    st.markdown(
        """
        <style>
            header[data-testid="stHeader"],
            div[data-testid="stToolbar"],
            div[data-testid="stDecoration"] {
                display: none !important;
                height: 0 !important;
            }
            .stApp,
            div[data-testid="stAppViewContainer"],
            section[data-testid="stMain"] {
                background-color: #080a0f !important;
                background-image:
                    radial-gradient(circle at 20% 10%, rgba(37, 99, 235, 0.22) 0%, transparent 45%),
                    radial-gradient(circle at 80% 85%, rgba(29, 78, 216, 0.14) 0%, transparent 45%) !important;
                color: #f8fafc !important;
            }
            .block-container {
                padding-top: 1.5rem !important;
                padding-bottom: 2rem !important;
            }
            .auth-card-header {
                background: rgba(18, 22, 34, 0.92);
                backdrop-filter: blur(16px);
                -webkit-backdrop-filter: blur(16px);
                border: 1px solid rgba(255, 255, 255, 0.1);
                border-bottom: none;
                border-radius: 20px 20px 0 0;
                padding: 26px 28px 16px 28px;
                text-align: center;
                box-shadow: 0 20px 45px -15px rgba(0, 0, 0, 0.7);
            }
            .auth-badge {
                display: inline-block;
                font-size: 0.75rem;
                font-weight: 700;
                letter-spacing: 0.06em;
                text-transform: uppercase;
                color: #93c5fd !important;
                background: rgba(37, 99, 235, 0.2);
                border: 1px solid rgba(96, 165, 250, 0.4);
                padding: 4px 12px;
                border-radius: 999px;
                margin-bottom: 12px;
            }
            h1.auth-title,
            .auth-card-header h1,
            .auth-card-header .auth-title {
                font-size: 1.85rem !important;
                font-weight: 800 !important;
                color: #ffffff !important;
                margin: 0 0 6px 0 !important;
                letter-spacing: -0.02em !important;
                line-height: 1.2 !important;
            }
            .auth-subtitle,
            .auth-card-header p {
                font-size: 0.92rem !important;
                color: #cbd5e1 !important;
                margin: 0 !important;
            }
            button[data-baseweb="tab"] p,
            button[data-baseweb="tab"] {
                color: #cbd5e1 !important;
                font-weight: 600 !important;
            }
            button[data-baseweb="tab"][aria-selected="true"] p,
            button[data-baseweb="tab"][aria-selected="true"] {
                color: #ffffff !important;
            }
            div[data-testid="stForm"] {
                background: rgba(18, 22, 34, 0.92) !important;
                backdrop-filter: blur(16px);
                -webkit-backdrop-filter: blur(16px);
                border: 1px solid rgba(255, 255, 255, 0.1) !important;
                border-radius: 16px !important;
                padding: 22px 24px !important;
                box-shadow: 0 15px 35px -12px rgba(0, 0, 0, 0.65) !important;
            }
            div[data-testid="stForm"] p,
            div[data-testid="stForm"] label,
            div[data-testid="stForm"] span {
                color: #e2e8f0 !important;
            }
            div[data-testid="stTextInput"] input {
                background-color: rgba(10, 13, 22, 0.92) !important;
                border: 1px solid rgba(148, 163, 184, 0.28) !important;
                border-radius: 10px !important;
                color: #ffffff !important;
                padding: 10px 12px !important;
            }
            div[data-testid="stTextInput"] input::placeholder {
                color: #64748b !important;
            }
            div[data-testid="stTextInput"] input:focus {
                border-color: #3b82f6 !important;
                box-shadow: 0 0 0 2px rgba(59, 130, 246, 0.28) !important;
            }
            div[data-testid="stFormSubmitButton"] button {
                background: linear-gradient(135deg, #2563eb, #1d4ed8) !important;
                color: #ffffff !important;
                font-weight: 600 !important;
                border: none !important;
                border-radius: 10px !important;
                padding: 10px 16px !important;
                box-shadow: 0 6px 18px rgba(37, 99, 235, 0.4) !important;
                transition: filter 0.2s ease, transform 0.15s ease !important;
            }
            div[data-testid="stFormSubmitButton"] button p {
                color: #ffffff !important;
            }
            div[data-testid="stFormSubmitButton"] button:hover {
                filter: brightness(1.12) !important;
                transform: translateY(-1px) !important;
            }
            .auth-footer {
                text-align: center;
                color: #94a3b8 !important;
                font-size: 0.82rem;
                margin-top: 18px;
            }
        </style>
        """,
        unsafe_allow_html=True,
    )

    _, col2, _ = st.columns([1, 1.45, 1])
    with col2:
        st.markdown(
            f"""
            <div class="auth-card-header">
                <div class="auth-badge">Controle Financeiro</div>
                <h1 class="auth-title">Painel Financeiro</h1>
                <p class="auth-subtitle">Acesso seguro ao seu workspace pessoal</p>
            </div>
            """,
            unsafe_allow_html=True,
        )

        tab_login, tab_cadastro = st.tabs(["🔐 Entrar", "✨ Criar Conta"])

        with tab_login:
            with st.form("form_login"):
                st.markdown("**Acesse suas finanças**")
                user_login = st.text_input("Usuário", placeholder="Seu usuário")
                pwd_login = st.text_input("Senha", type="password", placeholder="••••••••")
                btn_login = st.form_submit_button(
                    "Entrar no Painel",
                    use_container_width=True
                )

                if btn_login:
                    user_record = autenticar_usuario(
                        user_login.strip(),
                        pwd_login
                    )
                    if user_record:
                        criar_sessao(user_record[0], user_record[1])
                        st.rerun()
                    else:
                        st.error("Usuário ou senha incorretos.")

        with tab_cadastro:
            with st.form("form_cadastro"):
                st.markdown("**Crie sua conta pessoal**")
                user_novo = st.text_input("Novo Usuário", placeholder="Escolha um nome de usuário")
                pwd_novo = st.text_input("Nova Senha", type="password", placeholder="Mínimo de 4 caracteres")
                pwd_confirma = st.text_input(
                    "Confirmar Senha",
                    type="password",
                    placeholder="Repita a senha"
                )
                btn_cadastrar = st.form_submit_button(
                    "Cadastrar e Iniciar",
                    use_container_width=True
                )

                if btn_cadastrar:
                    user_limpo = user_novo.strip()
                    if not user_limpo or not pwd_novo or not pwd_confirma:
                        st.warning("Preencha todos os campos.")
                    elif len(pwd_novo) < 4:
                        st.warning("A senha deve ter pelo menos 4 caracteres.")
                    elif pwd_novo != pwd_confirma:
                        st.error("As senhas não coincidem.")
                    else:
                        sucesso, msg = registrar_usuario(
                            user_limpo,
                            pwd_novo
                        )
                        if sucesso:
                            user_record = autenticar_usuario(
                                user_limpo,
                                pwd_novo
                            )
                            criar_sessao(user_record[0], user_record[1])
                            st.rerun()
                        else:
                            st.error(msg)

        st.markdown(
            '<div class="auth-footer">Desenvolvido por André Dantas • Sistema Privado</div>',
            unsafe_allow_html=True,
        )
if not sessao_ativa:
    render_auth_page()
    st.stop()

# --- SESSÃO DO USUÁRIO ---
USER_ID = st.session_state["user_id"]
USUARIO = st.session_state["usuario_logado"]

st.sidebar.caption(f"Conectado como: **{USUARIO}**")
if st.sidebar.button("Sair (Logout)", use_container_width=True):
    encerrar_sessao()
    st.rerun()

st.sidebar.divider()

# --- SELETOR DE ANO E CÓPIA DO ANO ANTERIOR ---
anos_disponiveis = [2026, 2027, 2028]
ano_padrao = datetime.now().year if datetime.now().year in anos_disponiveis else 2026
if "ano_selecionado" not in st.session_state:
    st.session_state["ano_selecionado"] = ano_padrao

ANO = st.sidebar.selectbox(
    "📅 Ano de Referência",
    options=anos_disponiveis,
    index=anos_disponiveis.index(st.session_state["ano_selecionado"]),
    key="select_ano_referencia"
)
st.session_state["ano_selecionado"] = ANO

def copiar_dados_ano_anterior(user_id: int, ano_origem: int, ano_destino: int):
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute(
        """
        INSERT OR IGNORE INTO despesas (user_id, categoria, mes, ano, valor, pago, valor_centavos)
        SELECT user_id, categoria, mes, ?, valor, 0, COALESCE(valor_centavos, CAST(ROUND(valor * 100) AS INTEGER))
        FROM despesas
        WHERE user_id = ? AND ano = ?
        """,
        (ano_destino, user_id, ano_origem)
    )

    cursor.execute(
        """
        INSERT OR IGNORE INTO rendas (user_id, mes, ano, valor, valor_centavos)
        SELECT user_id, mes, ?, valor, COALESCE(valor_centavos, CAST(ROUND(valor * 100) AS INTEGER))
        FROM rendas
        WHERE user_id = ? AND ano = ?
        """,
        (ano_destino, user_id, ano_origem)
    )

    conn.commit()
    conn.close()

conn = get_connection()
cursor = conn.cursor()
cursor.execute(
    """
    SELECT
        (SELECT COUNT(*) FROM despesas WHERE user_id = ? AND ano = ?) +
        (SELECT COUNT(*) FROM rendas WHERE user_id = ? AND ano = ?)
    """,
    (USER_ID, ANO, USER_ID, ANO)
)
total_registros_ano = cursor.fetchone()[0]

cursor.execute(
    """
    SELECT
        (SELECT COUNT(*) FROM despesas WHERE user_id = ? AND ano = ?) +
        (SELECT COUNT(*) FROM rendas WHERE user_id = ? AND ano = ?)
    """,
    (USER_ID, ANO - 1, USER_ID, ANO - 1)
)
total_registros_anterior = cursor.fetchone()[0]
conn.close()

if total_registros_ano == 0:
    if total_registros_anterior > 0:
        st.sidebar.info(f"Sem lançamentos em {ANO}. Você pode copiar a estrutura de {ANO - 1} com pagamentos zerados.")
        if st.sidebar.button(f"📋 Copiar dados de {ANO - 1} para {ANO}", use_container_width=True):
            copiar_dados_ano_anterior(USER_ID, ANO - 1, ANO)
            st.rerun()
        if st.sidebar.button("🌱 Iniciar com categorias padrão", use_container_width=True):
            semear_dados_iniciais(USER_ID)
            st.rerun()
        st.stop()
    else:
        semear_dados_iniciais(USER_ID)

# --- OPERAÇÕES COM DADOS ---
def carregar_dados():
    conn = get_connection()
    df_desp = pd.read_sql_query(
        "SELECT id, categoria, mes, valor_centavos / 100.0 AS valor, pago "
        "FROM despesas WHERE user_id = ? AND ano = ?",
        conn,
        params=(USER_ID, ANO)
    )
    df_renda = pd.read_sql_query(
        "SELECT mes, valor_centavos / 100.0 AS valor "
        "FROM rendas WHERE user_id = ? AND ano = ?",
        conn,
        params=(USER_ID, ANO)
    )
    conn.close()

    if df_desp.empty:
        df_pivot = pd.DataFrame(columns=["Despesa"] + MESES)
        df_pago = pd.DataFrame(columns=["Despesa"] + MESES)
        totais = [0.0] * 12
    else:
        df_pivot = df_desp.pivot(
            index="categoria",
            columns="mes",
            values="valor"
        ).fillna(0.0)
        df_pago = df_desp.pivot(
            index="categoria",
            columns="mes",
            values="pago"
        ).fillna(0)

        for m in MESES:
            if m not in df_pivot.columns:
                df_pivot[m] = 0.0
            if m not in df_pago.columns:
                df_pago[m] = 0

        df_pivot = (
            df_pivot[MESES]
            .reset_index()
            .rename(columns={"categoria": "Despesa"})
        )
        df_pago = (
            df_pago[MESES]
            .reset_index()
            .rename(columns={"categoria": "Despesa"})
        )
        totais = [
            round(df_desp[df_desp["mes"] == m]["valor"].sum(), 2)
            for m in MESES
        ]

    rendas_dict = (
        dict(zip(df_renda["mes"], df_renda["valor"]))
        if not df_renda.empty
        else {}
    )
    rendas = [rendas_dict.get(m, 0.0) for m in MESES]
    sobras = [round(r - t, 2) for r, t in zip(rendas, totais)]

    df_resumo = pd.DataFrame({
        "Mês": MESES,
        "Total Gasto": totais,
        "Renda": rendas,
        "Sobra": sobras
    })

    return df_desp, df_pivot, df_pago, df_resumo, rendas_dict

def alternar_status_pagamento(despesa_id: int, novo_status: int):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "UPDATE despesas SET pago = ? WHERE id = ? AND user_id = ?",
        (novo_status, despesa_id, USER_ID)
    )
    conn.commit()
    conn.close()

def salvar_gasto(categoria: str, meses_alvo: list, valor: float, pago: bool):
    conn = get_connection()
    cursor = conn.cursor()
    pago_int = 1 if pago else 0
    for m in meses_alvo:
        cursor.execute("""
            INSERT INTO despesas
                (user_id, categoria, mes, ano, valor, valor_centavos, pago)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, categoria, mes, ano) DO UPDATE SET
                valor = excluded.valor,
                valor_centavos = excluded.valor_centavos,
                pago = excluded.pago
        """, (
            USER_ID,
            categoria,
            m,
            ANO,
            valor,
            para_centavos(valor),
            pago_int
        ))
    conn.commit()
    conn.close()

def salvar_renda(meses_alvo: list, novo_valor: float):
    conn = get_connection()
    cursor = conn.cursor()
    for m in meses_alvo:
        cursor.execute("""
            INSERT INTO rendas
                (user_id, mes, ano, valor, valor_centavos)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id, mes, ano) DO UPDATE SET
                valor = excluded.valor,
                valor_centavos = excluded.valor_centavos
        """, (
            USER_ID,
            m,
            ANO,
            novo_valor,
            para_centavos(novo_valor)
        ))
    conn.commit()
    conn.close()

def adicionar_categoria(categoria: str, meses_alvo: list):
    conn = get_connection()
    cursor = conn.cursor()
    for m in meses_alvo:
        cursor.execute("""
            INSERT OR IGNORE INTO despesas
                (user_id, categoria, mes, ano, valor, valor_centavos, pago)
            VALUES (?, ?, ?, ?, 0.0, 0, 0)
        """, (USER_ID, categoria, m, ANO))
    conn.commit()
    conn.close()

def remover_categoria(categoria: str, meses_alvo: list):
    conn = get_connection()
    cursor = conn.cursor()
    for m in meses_alvo:
        cursor.execute(
            "DELETE FROM despesas "
            "WHERE user_id = ? AND categoria = ? AND mes = ? AND ano = ?",
            (USER_ID, categoria, m, ANO)
        )
    conn.commit()
    conn.close()

# --- CARREGAR ESTADO ---
st.title(f"Painel Financeiro {ANO}")
df_desp_raw, df_despesas, df_pago, df_resumo, rendas_dict = carregar_dados()

# --- SELETOR MULTI-MÊS NA BARRA LATERAL ---
st.sidebar.header("Filtro de Meses")

idx_mes_atual = datetime.now().month - 1
mes_vigente = MESES[idx_mes_atual]

col_btn1, col_btn2 = st.sidebar.columns(2)
if col_btn1.button("Todos os Meses", use_container_width=True):
    st.session_state["filtro_meses_mult"] = MESES
    st.rerun()

if col_btn2.button("Mês Atual", use_container_width=True):
    st.session_state["filtro_meses_mult"] = [mes_vigente]
    st.rerun()

if "filtro_meses_mult" not in st.session_state:
    st.session_state["filtro_meses_mult"] = [mes_vigente]

selecao_bruta = st.sidebar.multiselect(
    "Meses Visíveis:",
    options=MESES,
    key="filtro_meses_mult"
)

meses_ativos = [m for m in MESES if m in selecao_bruta]
if not meses_ativos:
    meses_ativos = [mes_vigente]

rotulo_acao = (
    ", ".join(meses_ativos)
    if len(meses_ativos) <= 2
    else f"{len(meses_ativos)} meses selecionados"
)

if not df_desp_raw.empty:
    categorias_disponiveis = sorted(
        df_desp_raw[
            df_desp_raw["mes"].isin(meses_ativos)
        ]["categoria"].unique().tolist()
    )
else:
    categorias_disponiveis = []

st.sidebar.divider()
st.sidebar.markdown("### 🧾 Despesas")
st.sidebar.caption(f"Lançar ou atualizar · {rotulo_acao}")

if categorias_disponiveis:
    cat_sel = st.sidebar.selectbox("Despesa", categorias_disponiveis)

    # Os campos mostram os dados do primeiro mês ativo na ordem do calendário.
    sub_df = df_desp_raw[
        (df_desp_raw["categoria"] == cat_sel) &
        (df_desp_raw["mes"] == meses_ativos[0])
    ]
    val_atual = (
        float(sub_df["valor"].iloc[0])
        if not sub_df.empty
        else 0.0
    )
    pago_atual = (
        bool(sub_df["pago"].iloc[0])
        if not sub_df.empty
        else False
    )

    novo_valor = st.sidebar.number_input(
        "Valor (R$)",
        value=val_atual,
        step=10.0,
        format="%.2f"
    )
    marcado_pago = st.sidebar.checkbox(
        "✅ Marcar como Pago",
        value=pago_atual
    )

    if len(meses_ativos) > 1:
        st.sidebar.warning(
            "A aplicação em vários meses substituirá o valor e o status "
            "de pagamento em todos eles."
        )
        confirmar_aplicacao = st.sidebar.checkbox(
            "Confirmo aplicar a todos os meses selecionados"
        )
    else:
        confirmar_aplicacao = True

    texto_btn = (
        f"Salvar em {meses_ativos[0]}"
        if len(meses_ativos) == 1
        else f"Aplicar aos {len(meses_ativos)} Meses"
    )
    if st.sidebar.button(
        texto_btn,
        use_container_width=True,
        disabled=not confirmar_aplicacao
    ):
        salvar_gasto(cat_sel, meses_ativos, novo_valor, marcado_pago)
        st.sidebar.success(
            f"{cat_sel} salvo nos meses selecionados "
            f"({formatar_moeda(float(novo_valor))})!"
        )
        st.rerun()
else:
    st.sidebar.info("Nenhuma despesa encontrada nos meses selecionados.")

# Ajuste de Renda
st.sidebar.divider()
st.sidebar.subheader("💵 Renda mensal")
renda_ref = (
    float(rendas_dict.get(meses_ativos[0], 0.0))
    if meses_ativos
    else 0.0
)
nova_renda = st.sidebar.number_input(
    "Renda Mensal (R$)",
    value=renda_ref,
    step=50.0,
    format="%.2f"
)

texto_btn_renda = (
    f"Salvar Renda em {meses_ativos[0]}"
    if len(meses_ativos) == 1
    else f"Replicar Renda para {len(meses_ativos)} Meses"
)
if st.sidebar.button(texto_btn_renda, use_container_width=True):
    salvar_renda(meses_ativos, nova_renda)
    st.sidebar.success(f"Renda atualizada para {formatar_moeda(float(nova_renda))}!")
    st.rerun()

# Nova Despesa
st.sidebar.divider()
st.sidebar.subheader("➕ Nova despesa")
nova_cat = st.sidebar.text_input(
    "Nome da despesa",
    placeholder="Ex: Farmácia, Academia"
)
if st.sidebar.button("Adicionar aos Meses Selecionados", use_container_width=True):
    nome_limpo = nova_cat.strip()
    if nome_limpo:
        adicionar_categoria(nome_limpo, meses_ativos)
        st.sidebar.success(f"'{nome_limpo}' adicionada!")
        st.rerun()

# Remover Despesa
if categorias_disponiveis:
    st.sidebar.divider()
    st.sidebar.subheader("🗑️ Remover despesa")
    cat_para_remover = st.sidebar.selectbox(
        "Selecione para remover",
        categorias_disponiveis,
        key="del_cat_mult"
    )

    if st.sidebar.button(
        "🗑️ Remover dos Meses Selecionados",
        use_container_width=True,
        key="preparar_remocao_categoria"
    ):
        st.session_state["remocao_pendente"] = {
            "categoria": cat_para_remover,
            "meses": list(meses_ativos)
        }
        st.rerun()

    remocao_pendente = st.session_state.get("remocao_pendente")
    if remocao_pendente:
        categoria_pendente = remocao_pendente["categoria"]
        meses_pendentes = remocao_pendente["meses"]
        meses_texto = ", ".join(meses_pendentes)

        st.sidebar.warning(
            f"Confirma remover '{categoria_pendente}' dos meses "
            f"{meses_texto}? Essa ação não pode ser desfeita pelo app."
        )

        col_confirmar, col_cancelar = st.sidebar.columns(2)

        if col_confirmar.button(
            "Confirmar remoção",
            use_container_width=True,
            key="confirmar_remocao_categoria"
        ):
            remover_categoria(categoria_pendente, meses_pendentes)
            st.session_state.pop("remocao_pendente", None)
            st.rerun()

        if col_cancelar.button(
            "Cancelar",
            use_container_width=True,
            key="cancelar_remocao_categoria"
        ):
            st.session_state.pop("remocao_pendente", None)
            st.rerun()
# --- ALTERAÇÃO DE SENHA ---
st.sidebar.divider()
with st.sidebar.expander("🔑 Alterar Senha"):
    with st.form("form_mudar_senha"):
        pwd_atual = st.text_input("Senha Atual", type="password")
        pwd_nova1 = st.text_input("Nova Senha", type="password")
        pwd_nova2 = st.text_input("Confirmar Nova Senha", type="password")
        btn_alterar = st.form_submit_button(
            "Atualizar Senha",
            use_container_width=True
        )

        if btn_alterar:
            if not pwd_atual or not pwd_nova1 or not pwd_nova2:
                st.warning("Preencha todos os campos de senha.")
            elif len(pwd_nova1) < 4:
                st.warning("A nova senha deve ter no mínimo 4 caracteres.")
            elif pwd_nova1 != pwd_nova2:
                st.error("As novas senhas não coincidem.")
            else:
                ok, msg = alterar_senha_usuario(
                    USER_ID,
                    pwd_atual,
                    pwd_nova1
                )
                if ok:
                    st.success(msg)
                else:
                    st.error(msg)

# --- CONTROLE DE PRIVACIDADE ---
# --- INDICADORES ---
col_titulo, col_btn = st.columns([0.88, 0.12])

with col_titulo:
    if len(meses_ativos) == 1:
        st.subheader(f"Indicadores de {meses_ativos[0]}")
    elif len(meses_ativos) == 12:
        st.subheader(f"Indicadores Consolidados Anuais ({ANO})")
    else:
        st.subheader(f"Indicadores Consolidados: {rotulo_acao}")

with col_btn:
    rotulo_olho = (
        "👁️ Ocultar"
        if st.session_state["mostrar_valores"]
        else "🙈 Mostrar"
    )
    st.button(
        rotulo_olho,
        on_click=toggle_visibilidade,
        use_container_width=True
    )

df_resumo_filtrado = df_resumo[df_resumo["Mês"].isin(meses_ativos)]
total_gasto_sel = df_resumo_filtrado["Total Gasto"].sum()
total_renda_sel = df_resumo_filtrado["Renda"].sum()
total_sobra_sel = df_resumo_filtrado["Sobra"].sum()

conn = get_connection()
cursor = conn.cursor()
placeholders = ",".join("?" * len(meses_ativos))
cursor.execute(
    f"SELECT SUM(valor_centavos) / 100.0 FROM despesas "
    f"WHERE user_id = ? AND ano = ? AND pago = 1 "
    f"AND mes IN ({placeholders})",
    [USER_ID, ANO] + meses_ativos
)
total_pago_sel = cursor.fetchone()[0] or 0.0
conn.close()

c1, c2, c3, c4 = st.columns(4)
c1.metric("Renda Total", formatar_valor(total_renda_sel))
c2.metric("Total Previsto", formatar_valor(total_gasto_sel))
c3.metric("Total Quitado", formatar_valor(total_pago_sel))
c4.metric(
    "Balanço / Sobra",
    formatar_valor(total_sobra_sel),
    delta=formatar_valor(total_sobra_sel, delta=True),
    delta_color="normal"
)

if total_sobra_sel >= 0:
    st.success(
        f"✅ Saldo positivo no período: {formatar_valor(total_sobra_sel)}"
    )
else:
    st.error(
        f"⚠️ Saldo negativo no período: {formatar_valor(total_sobra_sel)}"
    )

st.divider()

# --- ABAS PRINCIPAIS ---
tab_desktop, tab_mobile, tab_simulador = st.tabs([
    "📊 Visão Geral & Tabelas",
    "📱 Modo Celular (Baixa Rápida)",
    "🎯 Simulador de Reserva & Poupança"
])

# ==========================================================
# ABA 1: VISÃO GERAL
# ==========================================================
with tab_desktop:
    st.subheader(f"Tabela de Despesas ({rotulo_acao})")
    with st.expander("📅 Fechamento e histórico mensal", expanded=False):
        st.caption(f"Resumo de {rotulo_acao} • {ANO}")

        dados_periodo = df_desp_raw[
            df_desp_raw["mes"].isin(meses_ativos)
        ]
        pendente_periodo = dados_periodo.loc[
            (dados_periodo["valor"] > 0) & (dados_periodo["pago"] == 0),
            "valor"
        ].sum()

        col_fechamento = st.columns(5)
        col_fechamento[0].metric("Renda", formatar_valor(total_renda_sel))
        col_fechamento[1].metric(
            "Previsto", formatar_valor(total_gasto_sel)
        )
        col_fechamento[2].metric("Pago", formatar_valor(total_pago_sel))
        col_fechamento[3].metric(
            "Pendências", formatar_valor(pendente_periodo)
        )
        col_fechamento[4].metric("Saldo", formatar_valor(total_sobra_sel))

        resumo_periodo_csv = pd.DataFrame([{
            "Período": rotulo_acao,
            "Ano": ANO,
            "Renda": total_renda_sel,
            "Despesas previstas": total_gasto_sel,
            "Despesas pagas": total_pago_sel,
            "Pendências": pendente_periodo,
            "Saldo": total_sobra_sel
        }]).to_csv(index=False).encode("utf-8-sig")

        st.download_button(
            "📥 Baixar fechamento do período (CSV)",
            data=resumo_periodo_csv,
            file_name=f"Fechamento_{USUARIO}_{ANO}.csv",
            mime="text/csv",
            use_container_width=True,
            key="fechamento_periodo_csv"
        )

        st.markdown("---")
        st.markdown(f"#### Histórico mensal de {ANO}")

        historico_fechamentos = df_resumo[
            ["Mês", "Renda", "Total Gasto", "Sobra"]
        ].copy()
        historico_fechamentos = historico_fechamentos.rename(
            columns={
                "Total Gasto": "Previsto",
                "Sobra": "Saldo"
            }
        )

        pagas_por_mes = (
            df_desp_raw[df_desp_raw["pago"] == 1]
            .groupby("mes")["valor"]
            .sum()
        )
        pendentes_por_mes = (
            df_desp_raw[
                (df_desp_raw["valor"] > 0) &
                (df_desp_raw["pago"] == 0)
            ]
            .groupby("mes")["valor"]
            .sum()
        )

        historico_fechamentos["Pagas"] = (
            historico_fechamentos["Mês"].map(pagas_por_mes).fillna(0.0)
        )
        historico_fechamentos["Pendências"] = (
            historico_fechamentos["Mês"].map(pendentes_por_mes).fillna(0.0)
        )
        historico_fechamentos = historico_fechamentos[
            ["Mês", "Renda", "Previsto", "Pagas", "Pendências", "Saldo"]
        ]

        st.dataframe(
            historico_fechamentos.style.format({
                "Renda": formatar_valor,
                "Previsto": formatar_valor,
                "Pagas": formatar_valor,
                "Pendências": formatar_valor,
                "Saldo": formatar_valor
            }),
            use_container_width=True
        )

        historico_csv = historico_fechamentos.to_csv(
            index=False
        ).encode("utf-8-sig")
        st.download_button(
            "📥 Baixar histórico mensal (CSV)",
            data=historico_csv,
            file_name=f"Historico_Fechamentos_{ANO}_{USUARIO}.csv",
            mime="text/csv",
            use_container_width=True,
            key="historico_fechamentos_csv"
        )


    if not df_despesas.empty:
        mostrar_zeradas = st.checkbox(
            "Mostrar despesas sem valor",
            value=False,
            help="Quando desmarcado, oculta linhas sem valor nos meses selecionados. Os dados não são apagados."
        )
        colunas_tabela = ["Despesa"] + meses_ativos
        df_exibicao = df_despesas[colunas_tabela].copy()

        if not mostrar_zeradas:
            df_exibicao = df_exibicao[
                df_exibicao[meses_ativos].gt(0).any(axis=1)
            ].copy()

        if df_exibicao.empty and not mostrar_zeradas:
            st.info(
                "Não há despesas com valor nos meses selecionados. "
                "Ative “Mostrar despesas sem valor” para exibir todas."
            )

        pago_indexed = df_pago.set_index("Despesa")
        valor_indexed = df_despesas.set_index("Despesa")
        mes_foco = meses_ativos[0]

        def classificar_status(nome_despesa):
            if (
                nome_despesa not in pago_indexed.index or
                nome_despesa not in valor_indexed.index
            ):
                return 1

            foi_pago = pago_indexed.loc[nome_despesa, mes_foco]
            valor_mes = valor_indexed.loc[nome_despesa, mes_foco]

            if foi_pago == 1:
                return 2
            elif valor_mes > 0:
                return 0
            return 1

        df_exibicao["_ordem_prioridade"] = (
            df_exibicao["Despesa"].apply(classificar_status)
        )
        df_exibicao = df_exibicao.sort_values(
            by=["_ordem_prioridade", "Despesa"],
            ascending=[True, True]
        ).reset_index(drop=True)

        df_exibicao["Despesa"] = df_exibicao.apply(
            lambda r: (
                f"✅ {r['Despesa']}"
                if r["_ordem_prioridade"] == 2
                else r["Despesa"]
            ),
            axis=1
        )
        df_exibicao = df_exibicao.drop(columns=["_ordem_prioridade"])

        def colorir_celulas_pagas(val_df):
            estilo = pd.DataFrame(
                "",
                index=val_df.index,
                columns=val_df.columns
            )
            for row_idx in val_df.index:
                nome_original = val_df.loc[row_idx, "Despesa"].replace("✅ ", "")
                if nome_original in pago_indexed.index:
                    for m in meses_ativos:
                        if (
                            m in pago_indexed.columns and
                            pago_indexed.loc[nome_original, m] == 1
                        ):
                            estilo.loc[row_idx, m] = (
                                "background-color: #1e4620; "
                                "color: #a3e635; font-weight: bold;"
                            )
            return estilo

        st.caption(
            "🟢 Células em verde indicam pagamentos quitados. "
            "Contas pendentes permanecem no topo da lista."
        )
        busca_despesa = st.text_input(
            "🔎 Buscar despesa",
            placeholder="Digite o nome da despesa...",
            key="busca_despesa_visao",
            live="0ms"
        )

        if busca_despesa.strip():
            nomes = df_exibicao["Despesa"].astype(str).str.replace(
                "✅ ", "", regex=False
            )
            df_exibicao = df_exibicao[
                nomes.str.contains(busca_despesa.strip(), case=False, na=False)
            ].copy()

        if df_exibicao.empty:
            st.info("Nenhuma despesa encontrada para essa busca.")

        styled_df = (
            df_exibicao.style
            .format({m: formatar_moeda for m in meses_ativos})
            .apply(colorir_celulas_pagas, axis=None)
        )
        st.dataframe(styled_df, use_container_width=True)

        # SEÇÃO DE EXPORTAÇÃO
        col_exp1, col_exp2, col_vazio = st.columns([1.5, 1.5, 4])

        buffer_excel = io.BytesIO()
        with pd.ExcelWriter(buffer_excel, engine="openpyxl") as writer:
            df_despesas.to_excel(
                writer,
                index=False,
                sheet_name=f"Despesas {ANO}"
            )
            df_resumo.to_excel(
                writer,
                index=False,
                sheet_name="Resumo Anual"
            )
        bytes_excel = buffer_excel.getvalue()

        csv_bytes = df_exibicao[
            ["Despesa"] + meses_ativos
        ].to_csv(index=False).encode("utf-8-sig")

        with col_exp1:
            st.download_button(
                label="📥 Baixar Excel Completo (.xlsx)",
                data=bytes_excel,
                file_name=f"Financas_{ANO}_{USUARIO}.xlsx",
                mime=(
                    "application/vnd.openxmlformats-officedocument."
                    "spreadsheetml.sheet"
                ),
                use_container_width=True
            )

        with col_exp2:
            st.download_button(
                label="📄 Baixar Tabela (.csv)",
                data=csv_bytes,
                file_name=f"Despesas_{USUARIO}_{rotulo_acao}.csv",
                mime="text/csv",
                use_container_width=True
            )

    st.divider()

    # GRÁFICOS
    col_graf, col_perfil = st.columns([1, 1])

    with col_graf:
        st.subheader("Evolução (Renda vs Gasto)")
        fig_evol = px.line(
            df_resumo_filtrado,
            x="Mês",
            y=["Total Gasto", "Renda"],
            markers=True
        )
        fig_evol.update_layout(
            title=f"Período selecionado: {rotulo_acao}",
            yaxis_tickprefix="R$ "
        )
        fig_evol.update_traces(
            hovertemplate=(
                "%{x}<br>%{fullData.name}: R$ %{y:,.2f}"
                "<extra></extra>"
            )
        )
        st.plotly_chart(fig_evol, use_container_width=True)

    with col_perfil:
        st.subheader("Perfil dos Gastos")
        df_desp_filtrado = df_desp_raw[
            df_desp_raw["mes"].isin(meses_ativos)
        ].copy()

        if (
            not df_desp_filtrado.empty and
            df_desp_filtrado["valor"].sum() > 0
        ):
            df_desp_filtrado["Grupo"] = (
                df_desp_filtrado["categoria"]
                .apply(classificar_tipo_despesa)
            )
            df_grupo = df_desp_filtrado.groupby(
                "Grupo",
                as_index=False
            )["valor"].sum()

            fig_donut = px.pie(
                df_grupo,
                values="valor",
                names="Grupo",
                hole=0.45,
                color_discrete_sequence=[
                    "#1f77b4",
                    "#ff7f0e",
                    "#2ca02c"
                ]
            )
            fig_donut.update_layout(
                title=f"Período selecionado: {rotulo_acao}"
            )
            fig_donut.update_traces(
                textinfo="percent+label",
                hovertemplate=(
                    "%{label}<br>R$ %{value:,.2f}<br>%{percent}"
                    "<extra></extra>"
                )
            )
            st.plotly_chart(fig_donut, use_container_width=True)
        else:
            st.info("Nenhum dado para compor a distribuição dos gastos.")

# ====================================================
# ABA 2: MODO CELULAR
# ====================================================
with tab_mobile:
    mes_mobile = meses_ativos[0]
    st.subheader(f"Checklist de Contas - {mes_mobile}")
    st.caption("Toque em Pagar para dar baixa na conta. Contas sem valor não aparecem neste checklist.")

    filtro_contas = st.radio(
        "Mostrar contas",
        ["Todas", "Pendentes", "Pagas"],
        horizontal=True,
        key="filtro_contas_mobile"
    )

    df_mob = df_desp_raw[df_desp_raw["mes"] == mes_mobile].copy()

    if not df_mob.empty:
        pendentes = df_mob[
            (df_mob["pago"] == 0) & (df_mob["valor"] > 0)
        ].sort_values("categoria")

        pagas = df_mob[
            (df_mob["pago"] == 1) & (df_mob["valor"] > 0)
        ].sort_values("categoria")

        total_contas_mes = len(pendentes) + len(pagas)
        progresso_pagamento = (
            len(pagas) / total_contas_mes
            if total_contas_mes
            else 0.0
        )

        if total_contas_mes:
            st.progress(
                progresso_pagamento,
                text=(
                    f"Contas pagas: {len(pagas)} de "
                    f"{total_contas_mes} ({progresso_pagamento:.0%})"
                )
            )
        else:
            st.caption("Nenhuma conta com valor cadastrada neste mês.")

        if filtro_contas != "Pagas":
            st.markdown(f"### ⏳ Pendentes ({len(pendentes)})")

            if pendentes.empty:
                st.success(
                    f"🎉 Todas as contas com valor de {mes_mobile} "
                    "estão quitadas!"
                )
            else:
                for _, r in pendentes.iterrows():
                    with st.container(border=True):
                        c_info, c_btn = st.columns([0.72, 0.28])
                        with c_info:
                            st.markdown(
                                f"**{escape(str(r['categoria']))}**"
                            )
                            st.markdown(
                                formatar_moeda(float(r["valor"]))
                            )
                        with c_btn:
                            if st.button(
                                "Pagar",
                                key="mob_btn_p_{}".format(r["id"]),
                                type="primary",
                                use_container_width=True
                            ):
                                alternar_status_pagamento(r["id"], 1)
                                st.rerun()

                total_pendente_mes = round(pendentes["valor"].sum(), 2)
                st.warning(
                    f"💰 Total a pagar: "
                    f"{formatar_moeda(total_pendente_mes)}"
                )

        if filtro_contas != "Pendentes":
            st.markdown("---")
            st.markdown(f"### ✅ Pagas ({len(pagas)})")

            if pagas.empty:
                st.info("Nenhuma conta paga neste mês ainda.")
            else:
                for _, r in pagas.iterrows():
                    with st.container(border=True):
                        c_info, c_btn = st.columns([0.72, 0.28])
                        with c_info:
                            st.markdown(
                                f"~~{escape(str(r['categoria']))}~~"
                            )
                            st.caption(
                                f"Quitada · "
                                f"{formatar_moeda(float(r['valor']))}"
                            )
                        with c_btn:
                            if st.button(
                                "Desfazer",
                                key="mob_btn_ok_{}".format(r["id"]),
                                type="secondary",
                                use_container_width=True
                            ):
                                alternar_status_pagamento(r["id"], 0)
                                st.rerun()

                total_pago_mes = round(pagas["valor"].sum(), 2)
                st.success(
                    f"✅ Total quitado: {formatar_moeda(total_pago_mes)}"
                )
    else:
        st.info("Nenhuma despesa para exibir.")

with tab_simulador:
    st.subheader("🎯 Simulador de Projeção & Metas Financeiras")
    st.write(
        f"Calcule quanto você acumula até o final de {ANO} poupando "
        "uma fração da sua renda ou reduzindo gastos."
    )

    col_sim1, col_sim2 = st.columns([1, 1])

    idx_atual = datetime.now().month - 1
    meses_restantes = 12 - idx_atual

    with col_sim1:
        renda_media = total_renda_sel / max(1, len(meses_ativos))
        pct_reserva = st.slider(
            "Percentual de economia mensal da renda (%)",
            min_value=5,
            max_value=50,
            value=15,
            step=5
        )
        aporte_mensal = renda_media * (pct_reserva / 100.0)
        corte_extra = st.number_input(
            "Economia ou corte adicional por mês (R$)",
            value=200.0,
            step=50.0
        )

        total_poupado_mes = aporte_mensal + corte_extra
        total_acumulado_ano = total_poupado_mes * meses_restantes

        st.info(
            f"📅 **Meses restantes até Dezembro de {ANO}:** "
            f"{meses_restantes} meses"
        )
        st.metric(
            "Economia Estimada por Mês",
            f"{formatar_moeda(float(total_poupado_mes))}"
        )
        st.metric(
            "Patrimônio / Reserva até o Fim do Ano",
            f"{formatar_moeda(float(total_acumulado_ano))}"
        )

    with col_sim2:
        meses_proj = MESES[idx_atual:]
        valores_proj = [
            (i + 1) * total_poupado_mes
            for i in range(len(meses_proj))
        ]
        df_proj = pd.DataFrame({
            "Mês": meses_proj,
            "Reserva Acumulada": valores_proj
        })

        fig_proj = px.bar(
            df_proj,
            x="Mês",
            y="Reserva Acumulada",
            text_auto=".2f",
            title="Crescimento da Reserva Mês a Mês",
            color_discrete_sequence=["#10b981"]
        )
        fig_proj.update_layout(yaxis_tickprefix="R$ ")
        st.plotly_chart(fig_proj, use_container_width=True)

# --- ASSINATURA / CRÉDITOS ---
st.sidebar.divider()
st.sidebar.caption("🛠️ Sistema desenvolvido por André Dantas")
st.sidebar.caption(f"Versão {ANO} • Todos os direitos reservados")
