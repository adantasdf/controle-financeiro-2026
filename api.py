import hashlib
import os
import secrets
import sqlite3
import time
import unicodedata
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_FILE = os.path.join(BASE_DIR, "financas.db")
TIMEOUT_SESSAO = 3600  # 1 hora na API

MESES = [
    "Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho",
    "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro",
]

CATEGORIAS_TEMPLATE = [
    "Moradia (Aluguel / Condomínio)",
    "Energia Elétrica",
    "Água & Saneamento",
    "Internet & Celular",
    "Supermercado & Alimentação",
    "Transporte & Combustível",
    "Cartão de Crédito",
    "Assinaturas & Lazer",
]

app = FastAPI(title="Finanças API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def get_conn():
    conn = sqlite3.connect(DB_FILE, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn


def hash_senha(senha: str) -> str:
    salt = "financas_sec_salt_2026_"
    return hashlib.sha256((salt + senha).encode("utf-8")).hexdigest()


def criar_sessao_db(user_id: int, username: str) -> str:
    token = secrets.token_urlsafe(32)
    expira_em = time.time() + TIMEOUT_SESSAO
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("DELETE FROM sessoes WHERE expira_em < ?", (time.time(),))
    cur.execute(
        "INSERT INTO sessoes (token, user_id, username, expira_em) VALUES (?, ?, ?, ?)",
        (token, user_id, username, expira_em),
    )
    conn.commit()
    conn.close()
    return token


def obter_usuario_atual(authorization: Optional[str] = Header(default=None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Token ausente")
    token = authorization.split(" ", 1)[1].strip()
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "SELECT user_id, username, expira_em FROM sessoes WHERE token = ?",
        (token,),
    )
    row = cur.fetchone()
    if not row or row["expira_em"] < time.time():
        if row:
            cur.execute("DELETE FROM sessoes WHERE token = ?", (token,))
            conn.commit()
        conn.close()
        raise HTTPException(status_code=401, detail="Sessão expirada")
    conn.close()
    return {"user_id": row["user_id"], "username": row["username"]}


class AuthPayload(BaseModel):
    username: str
    senha: str


class TogglePagoPayload(BaseModel):
    pago: int


class RendaPayload(BaseModel):
    ano: int
    mes: str
    valor: float


class DespesaCreatePayload(BaseModel):
    ano: int
    mes: str
    categoria: str
    valor: float
    pago: int = 0


class DespesaUpdatePayload(BaseModel):
    categoria: Optional[str] = None
    valor: Optional[float] = None
    pago: Optional[int] = None


class CopiarAnoPayload(BaseModel):
    ano_origem: int
    ano_destino: int


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/auth/login")
def login(payload: AuthPayload):
    user_limpo = payload.username.strip()
    h = hash_senha(payload.senha)
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "SELECT id, username FROM usuarios WHERE username = ? AND senha_hash = ?",
        (user_limpo, h),
    )
    user = cur.fetchone()
    conn.close()
    if not user:
        raise HTTPException(status_code=401, detail="Usuário ou senha incorretos.")
    token = criar_sessao_db(user["id"], user["username"])
    return {"token": token, "username": user["username"]}


@app.post("/auth/register")
def register(payload: AuthPayload):
    user_limpo = payload.username.strip()
    if not user_limpo or len(payload.senha) < 4:
        raise HTTPException(
            status_code=400,
            detail="Informe usuário e senha com pelo menos 4 caracteres.",
        )
    h = hash_senha(payload.senha)
    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "INSERT INTO usuarios (username, senha_hash) VALUES (?, ?)",
            (user_limpo, h),
        )
        user_id = cur.lastrowid
        ano_atual = 2026
        for m in MESES:
            cur.execute(
                "INSERT OR IGNORE INTO rendas (user_id, mes, ano, valor, valor_centavos) VALUES (?, ?, ?, 0.0, 0)",
                (user_id, m, ano_atual),
            )
            for cat in CATEGORIAS_TEMPLATE:
                cur.execute(
                    "INSERT OR IGNORE INTO despesas (user_id, categoria, mes, ano, valor, pago, valor_centavos) VALUES (?, ?, ?, ?, 0.0, 0, 0)",
                    (user_id, cat, m, ano_atual),
                )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        raise HTTPException(status_code=409, detail="Usuário já existe.")
    conn.close()
    token = criar_sessao_db(user_id, user_limpo)
    return {"token": token, "username": user_limpo}


@app.get("/resumo")
def resumo(ano: int, mes: str, usuario=Depends(obter_usuario_atual)):
    uid = usuario["user_id"]
    conn = get_conn()
    cur = conn.cursor()

    cur.execute(
        "SELECT COALESCE(SUM(valor), 0.0) AS total FROM rendas WHERE user_id = ? AND ano = ? AND mes = ?",
        (uid, ano, mes),
    )
    renda = cur.fetchone()["total"] or 0.0

    cur.execute(
        """
        SELECT id, categoria, valor, pago
        FROM despesas
        WHERE user_id = ? AND ano = ? AND mes = ?
        ORDER BY pago ASC, categoria ASC
        """,
        (uid, ano, mes),
    )
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()

    previsto = sum(float(r["valor"] or 0.0) for r in rows)
    pago = sum(float(r["valor"] or 0.0) for r in rows if int(r["pago"] or 0) == 1)
    return {
        "renda": float(renda),
        "previsto": previsto,
        "pago": pago,
        "despesas": rows,
    }


@app.patch("/despesas/{despesa_id}/pago")
def toggle_pago(despesa_id: int, payload: TogglePagoPayload, usuario=Depends(obter_usuario_atual)):
    uid = usuario["user_id"]
    novo_status = 1 if payload.pago else 0
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "UPDATE despesas SET pago = ? WHERE id = ? AND user_id = ?",
        (novo_status, despesa_id, uid),
    )
    if cur.rowcount == 0:
        conn.close()
        raise HTTPException(status_code=404, detail="Despesa não encontrada.")
    conn.commit()
    conn.close()
    return {"ok": True}


@app.post("/ano/copiar")
def copiar_ano(payload: CopiarAnoPayload, usuario=Depends(obter_usuario_atual)):
    uid = usuario["user_id"]
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        """
        INSERT OR IGNORE INTO despesas (user_id, categoria, mes, ano, valor, pago, valor_centavos)
        SELECT user_id, categoria, mes, ?, valor, 0, COALESCE(valor_centavos, CAST(ROUND(valor * 100) AS INTEGER))
        FROM despesas
        WHERE user_id = ? AND ano = ?
        """,
        (payload.ano_destino, uid, payload.ano_origem),
    )
    cur.execute(
        """
        INSERT OR IGNORE INTO rendas (user_id, mes, ano, valor, valor_centavos)
        SELECT user_id, mes, ?, valor, COALESCE(valor_centavos, CAST(ROUND(valor * 100) AS INTEGER))
        FROM rendas
        WHERE user_id = ? AND ano = ?
        """,
        (payload.ano_destino, uid, payload.ano_origem),
    )
    conn.commit()
    conn.close()
    return {"ok": True}


@app.put("/renda")
def salvar_renda(payload: RendaPayload, usuario=Depends(obter_usuario_atual)):
    uid = usuario["user_id"]
    valor_float = round(float(payload.valor), 2)
    valor_centavos = int(round(valor_float * 100))
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "SELECT id FROM rendas WHERE user_id = ? AND ano = ? AND mes = ?",
        (uid, payload.ano, payload.mes),
    )
    existente = cur.fetchone()
    if existente:
        cur.execute(
            "UPDATE rendas SET valor = ?, valor_centavos = ? WHERE id = ? AND user_id = ?",
            (valor_float, valor_centavos, existente["id"], uid),
        )
    else:
        cur.execute(
            "INSERT INTO rendas (user_id, mes, ano, valor, valor_centavos) VALUES (?, ?, ?, ?, ?)",
            (uid, payload.mes, payload.ano, valor_float, valor_centavos),
        )
    conn.commit()
    conn.close()
    return {"ok": True, "valor": valor_float}


@app.post("/despesas")
def criar_despesa(payload: DespesaCreatePayload, usuario=Depends(obter_usuario_atual)):
    uid = usuario["user_id"]
    cat = payload.categoria.strip()
    if not cat:
        raise HTTPException(status_code=400, detail="Categoria é obrigatória.")
    valor_float = round(float(payload.valor), 2)
    valor_centavos = int(round(valor_float * 100))
    pago_int = 1 if payload.pago else 0
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO despesas (user_id, categoria, mes, ano, valor, pago, valor_centavos)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (uid, cat, payload.mes, payload.ano, valor_float, pago_int, valor_centavos),
    )
    novo_id = cur.lastrowid
    conn.commit()
    conn.close()
    return {"ok": True, "id": novo_id}


@app.patch("/despesas/{despesa_id}")
def atualizar_despesa(despesa_id: int, payload: DespesaUpdatePayload, usuario=Depends(obter_usuario_atual)):
    uid = usuario["user_id"]
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "SELECT id, categoria, valor, pago FROM despesas WHERE id = ? AND user_id = ?",
        (despesa_id, uid),
    )
    row = cur.fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="Despesa não encontrada.")

    nova_cat = payload.categoria.strip() if payload.categoria is not None else row["categoria"]
    if not nova_cat:
        conn.close()
        raise HTTPException(status_code=400, detail="Categoria não pode ficar vazia.")

    novo_valor = round(float(payload.valor), 2) if payload.valor is not None else float(row["valor"] or 0.0)
    novos_centavos = int(round(novo_valor * 100))
    novo_pago = (1 if payload.pago else 0) if payload.pago is not None else int(row["pago"] or 0)

    cur.execute(
        """
        UPDATE despesas
        SET categoria = ?, valor = ?, pago = ?, valor_centavos = ?
        WHERE id = ? AND user_id = ?
        """,
        (nova_cat, novo_valor, novo_pago, novos_centavos, despesa_id, uid),
    )
    conn.commit()
    conn.close()
    return {"ok": True}


@app.delete("/despesas/{despesa_id}")
def excluir_despesa(despesa_id: int, usuario=Depends(obter_usuario_atual)):
    uid = usuario["user_id"]
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "DELETE FROM despesas WHERE id = ? AND user_id = ?",
        (despesa_id, uid),
    )
    if cur.rowcount == 0:
        conn.close()
        raise HTTPException(status_code=404, detail="Despesa não encontrada.")
    conn.commit()
    conn.close()
    return {"ok": True}
