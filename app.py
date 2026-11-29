from werkzeug.security import generate_password_hash, check_password_hash
import re
import os
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from dotenv import load_dotenv
from flask import flash, session, Flask, current_app, redirect, render_template, render_template_string, request, url_for
import psycopg

load_dotenv()

app = Flask(__name__)
app.config["SECRET_KEY"] = os.getenv("SECRET_KEY", "dev-key")
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=180)
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"


@app.before_request
def _tornar_sessao_permanente():
    session.permanent = True


def get_db_connection():
    return psycopg.connect(
        host=os.getenv("DB_HOST", "127.0.0.1"),
        port=os.getenv("DB_PORT", "5432"),
        dbname=os.getenv("DB_NAME", "simplogestao_db"),
        user=os.getenv("DB_USER", "simplogestao_user"),
        password=os.getenv("DB_PASSWORD", ""),
    )



app.config["GET_DB_CONN"] = get_db_connection
def _somente_digitos(valor):
    return re.sub(r"[^0-9]", "", valor or "")

def _empresas_autenticadas_set():
    raw = session.get("empresas_autenticadas", [])
    return {int(x) for x in raw if str(x).isdigit()}

def _marcar_empresa_autenticada(empresa_id):
    auth_set = _empresas_autenticadas_set()
    auth_set.add(int(empresa_id))
    session["empresas_autenticadas"] = sorted(auth_set)
    sess_set = {int(x) for x in session.get("empresas_sessao", []) if str(x).isdigit()}
    sess_set.add(int(empresa_id))
    session["empresas_sessao"] = sorted(sess_set)
    session["empresa_id"] = int(empresa_id)

# --- VINCULO CONTA PLATAFORMA (USUARIO <-> EMPRESA) ---
def _garantir_vinculo_usuario_empresas():
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS usuario_empresas (
                    id SERIAL PRIMARY KEY,
                    usuario_id INTEGER NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
                    empresa_id INTEGER NOT NULL REFERENCES empresas(id) ON DELETE CASCADE,
                    criado_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE (usuario_id, empresa_id)
                );
                """
            )
        conn.commit()


def _vincular_empresa_a_conta(empresa_id):
    usuario_id = session.get("usuario_id")
    if not usuario_id or not empresa_id:
        return
    _garantir_vinculo_usuario_empresas()
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO usuario_empresas (usuario_id, empresa_id)
                VALUES (%s, %s)
                ON CONFLICT (usuario_id, empresa_id) DO NOTHING;
                """,
                (int(usuario_id), int(empresa_id)),
            )
            cur.execute(
                """
                UPDATE usuarios
                SET empresa_id = COALESCE(empresa_id, %s)
                WHERE id = %s;
                """,
                (int(empresa_id), int(usuario_id)),
            )
        conn.commit()


def _ids_empresas_da_conta():
    usuario_id = session.get("usuario_id")
    if not usuario_id:
        return set()
    _garantir_vinculo_usuario_empresas()
    ids = set()
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT empresa_id FROM usuario_empresas WHERE usuario_id = %s;",
                (int(usuario_id),),
            )
            for (eid,) in cur.fetchall():
                if eid:
                    ids.add(int(eid))
            cur.execute(
                "SELECT empresa_id FROM usuarios WHERE id = %s AND empresa_id IS NOT NULL;",
                (int(usuario_id),),
            )
            row = cur.fetchone()
            if row and row[0]:
                ids.add(int(row[0]))
    return ids


def _empresas_visiveis_ids():
    if not session.get("usuario_id"):
        return set()
    return _ids_empresas_da_conta()


def _garantir_colunas_empresas():
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("ALTER TABLE empresas ADD COLUMN IF NOT EXISTS senha_hash VARCHAR(255);")
            cur.execute("ALTER TABLE empresas ADD COLUMN IF NOT EXISTS doc_digits VARCHAR(20);")
            cur.execute(
                """
                ALTER TABLE empresas
                    ADD COLUMN IF NOT EXISTS nome_fantasia VARCHAR(160),
                    ADD COLUMN IF NOT EXISTS inscricao_estadual VARCHAR(40),
                    ADD COLUMN IF NOT EXISTS inscricao_municipal VARCHAR(40),
                    ADD COLUMN IF NOT EXISTS regime_tributario VARCHAR(60),
                    ADD COLUMN IF NOT EXISTS telefone VARCHAR(40),
                    ADD COLUMN IF NOT EXISTS email VARCHAR(140),
                    ADD COLUMN IF NOT EXISTS responsavel VARCHAR(140),
                    ADD COLUMN IF NOT EXISTS cep VARCHAR(12),
                    ADD COLUMN IF NOT EXISTS rua VARCHAR(160),
                    ADD COLUMN IF NOT EXISTS numero VARCHAR(30),
                    ADD COLUMN IF NOT EXISTS complemento VARCHAR(120),
                    ADD COLUMN IF NOT EXISTS bairro VARCHAR(120),
                    ADD COLUMN IF NOT EXISTS cidade VARCHAR(120),
                    ADD COLUMN IF NOT EXISTS observacoes TEXT;
                """
            )
            cur.execute("SELECT id, nome, documento, senha_hash, doc_digits FROM empresas ORDER BY id ASC;")
            rows = cur.fetchall()
            for emp_id, nome, doc, s_hash, d_dig in rows:
                novo_dig = _somente_digitos(doc) or f"EMP{emp_id:04d}"
                novo_hash = s_hash or generate_password_hash("123456")
                if novo_dig != (d_dig or "") or novo_hash != (s_hash or ""):
                    cur.execute(
                        "UPDATE empresas SET doc_digits = %s, senha_hash = %s WHERE id = %s;",
                        (novo_dig, novo_hash, emp_id),
                    )
        conn.commit()

def get_empresa_ativa(conn, empresa_id=None):
    target_id = empresa_id if empresa_id is not None else session.get("empresa_id")
    if not target_id:
        return None
    with conn.cursor() as cur:
        cur.execute("SELECT id, nome, documento, status FROM empresas WHERE id = %s LIMIT 1;", (int(target_id),))
        return cur.fetchone()



def _formatar_empresa_ctx(emp):
    if not emp:
        return None
    if isinstance(emp, dict):
        return {
            "id": emp.get("id"),
            "nome": emp.get("nome") or "Empresa",
            "documento": emp.get("documento") or "",
            "status": emp.get("status") or "Conectada",
        }
    return {
        "id": emp[0] if len(emp) > 0 else None,
        "nome": emp[1] if len(emp) > 1 and emp[1] else "Empresa",
        "documento": (emp[2] if len(emp) > 2 and emp[2] else ""),
        "status": emp[3] if len(emp) > 3 and emp[3] else "Conectada",
    }


@app.context_processor
def inject_globals():
    def safe_url(endpoint, fallback="#"):
        if endpoint in current_app.view_functions:
            return url_for(endpoint)
        return fallback

    empresa_info = None
    try:
        with get_db_connection() as conn:
            emp = get_empresa_ativa(conn, session.get("empresa_id"))
            empresa_info = _formatar_empresa_ctx(emp)
            if empresa_info and empresa_info.get("nome"):
                session["empresa_nome"] = empresa_info["nome"]
    except Exception:
        empresa_info = None

    if not empresa_info and session.get("empresa_id") and session.get("empresa_nome"):
        empresa_info = {
            "id": session.get("empresa_id"),
            "nome": session.get("empresa_nome"),
            "documento": "",
            "status": "Conectada",
        }

    empresas_usuario = []
    try:
        ids_conta = sorted(_ids_empresas_da_conta())
        if ids_conta:
            placeholders = ",".join(["%s"] * len(ids_conta))
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"SELECT id, nome, documento, doc_digits, status FROM empresas WHERE id IN ({placeholders}) ORDER BY nome ASC;",
                        tuple(ids_conta),
                    )
                    rows_emp = cur.fetchall()
            ativo_id = session.get("empresa_id")
            for r in rows_emp:
                nome_emp = (r[1] or "Empresa").strip()
                partes = [p[0].upper() for p in nome_emp.split() if p][:2]
                iniciais = "".join(partes) if partes else "EM"
                empresas_usuario.append({
                    "id": r[0],
                    "nome": nome_emp,
                    "documento": r[2] or r[3] or "",
                    "status": r[4] or "Ativa",
                    "iniciais": iniciais,
                    "ativa": (ativo_id == r[0]),
                })
    except Exception:
        empresas_usuario = []

    return {
        "safe_url": safe_url,
        "empresa_ativa": empresa_info,
        "empresas_usuario": empresas_usuario,
    }

@app.route("/")
def index():
    return redirect(url_for("clientes"))


def _garantir_colunas_clientes(conn):
    with conn.cursor() as cur:
        cur.execute(
            """
            ALTER TABLE clientes
                ADD COLUMN IF NOT EXISTS cpf VARCHAR(20),
                ADD COLUMN IF NOT EXISTS cpf_digits VARCHAR(11),
                ADD COLUMN IF NOT EXISTS cep VARCHAR(10),
                ADD COLUMN IF NOT EXISTS endereco VARCHAR(200),
                ADD COLUMN IF NOT EXISTS rua VARCHAR(160),
                ADD COLUMN IF NOT EXISTS numero VARCHAR(30),
                ADD COLUMN IF NOT EXISTS complemento VARCHAR(120),
                ADD COLUMN IF NOT EXISTS bairro VARCHAR(120),
                ADD COLUMN IF NOT EXISTS cidade VARCHAR(120);
            """
        )
    conn.commit()


def _montar_endereco_resumo(rua, numero, complemento, bairro, cidade, endereco_fallback=None):
    partes = []
    rua_num = " - ".join([p for p in [rua, numero] if p])
    if rua_num:
        partes.append(rua_num)
    if complemento:
        partes.append(complemento)
    if bairro:
        partes.append(bairro)
    if cidade:
        partes.append(cidade)
    if partes:
        return ", ".join(partes)[:200]
    return (endereco_fallback or "")[:200] or None


@app.route("/clientes", methods=["GET", "POST"])
def clientes():
    with get_db_connection() as conn:
        _garantir_colunas_clientes(conn)
        empresa = get_empresa_ativa(conn, session.get("empresa_id"))
        empresa_id = empresa[0] if empresa else None
        if request.method == "POST" and not empresa_id:
            flash("Selecione ou cadastre uma empresa antes de acessar esta area.", "warning")
            return redirect(url_for("empresas"))
        acao = (request.form.get("acao") or "cadastrar").strip().lower()
        cliente_editar_id = request.args.get("editar", type=int)

        if request.method == "POST":
            if acao == "editar":
                cli_id = request.form.get("cliente_id", type=int)
                nome = (request.form.get("nome") or "").strip()
                cpf = (request.form.get("cpf") or "").strip() or None
                cpf_digits = _somente_digitos(cpf) if cpf else None
                telefone = (request.form.get("telefone") or "").strip() or None
                email = (request.form.get("email") or "").strip() or None
                cep = (request.form.get("cep") or "").strip() or None
                rua = (request.form.get("rua") or "").strip() or None
                numero = (request.form.get("numero") or "").strip() or None
                complemento = (request.form.get("complemento") or "").strip() or None
                bairro = (request.form.get("bairro") or "").strip() or None
                cidade = (request.form.get("cidade") or "").strip() or None
                endereco = _montar_endereco_resumo(
                    rua, numero, complemento, bairro, cidade, request.form.get("endereco")
                )

                if not cli_id:
                    flash("Cliente invalido para edicao.", "warning")
                elif not nome:
                    flash("Informe o nome completo do cliente.", "warning")
                    return redirect(url_for("clientes", editar=cli_id))
                elif cpf_digits and len(cpf_digits) != 11:
                    flash("Informe um CPF valido com 11 digitos.", "warning")
                    return redirect(url_for("clientes", editar=cli_id))
                else:
                    duplicado = False
                    if cpf_digits:
                        with conn.cursor() as cur:
                            cur.execute(
                                """
                                SELECT id FROM clientes
                                WHERE empresa_id = %s AND cpf_digits = %s AND id <> %s;
                                """,
                                (empresa_id, cpf_digits, cli_id),
                            )
                            if cur.fetchone():
                                duplicado = True
                    if duplicado:
                        flash("Ja existe outro cliente com este CPF nesta empresa.", "warning")
                        return redirect(url_for("clientes", editar=cli_id))

                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            UPDATE clientes
                               SET nome = %s,
                                   cpf = %s,
                                   cpf_digits = %s,
                                   telefone = %s,
                                   email = %s,
                                   cep = %s,
                                   endereco = %s,
                                   rua = %s,
                                   numero = %s,
                                   complemento = %s,
                                   bairro = %s,
                                   cidade = %s
                             WHERE id = %s AND empresa_id = %s;
                            """,
                            (
                                nome, cpf, cpf_digits, telefone, email, cep, endereco,
                                rua, numero, complemento, bairro, cidade,
                                cli_id, empresa_id,
                            ),
                        )
                        atualizado = cur.rowcount
                    conn.commit()
                    if atualizado:
                        flash("Cliente atualizado com sucesso.", "success")
                    else:
                        flash("Cliente nao encontrado nesta empresa.", "warning")
                return redirect(url_for("clientes"))

            elif acao == "excluir":
                cli_id = request.form.get("cliente_id", type=int)
                if not cli_id:
                    flash("Cliente invalido para exclusao.", "warning")
                else:
                    try:
                        with conn.cursor() as cur:
                            cur.execute(
                                "SELECT nome FROM clientes WHERE id = %s AND empresa_id = %s;",
                                (cli_id, empresa_id),
                            )
                            row_cli = cur.fetchone()
                            if not row_cli:
                                flash("Cliente nao encontrado nesta empresa.", "warning")
                            else:
                                nome_cli = row_cli[0]
                                tem_vendas = False
                                cur.execute("SELECT to_regclass('public.vendas');")
                                reg_v = cur.fetchone()
                                if reg_v and reg_v[0]:
                                    cur.execute(
                                        """
                                        SELECT 1 FROM information_schema.columns
                                        WHERE table_schema = 'public' AND table_name = 'vendas' AND column_name = 'cliente_id'
                                        LIMIT 1;
                                        """
                                    )
                                    if cur.fetchone():
                                        cur.execute(
                                            "SELECT 1 FROM vendas WHERE cliente_id = %s AND empresa_id = %s LIMIT 1;",
                                            (cli_id, empresa_id),
                                        )
                                        if cur.fetchone():
                                            tem_vendas = True
                                if tem_vendas:
                                    flash("Nao e possivel excluir: este cliente possui vendas registradas.", "warning")
                                else:
                                    cur.execute(
                                        "DELETE FROM clientes WHERE id = %s AND empresa_id = %s;",
                                        (cli_id, empresa_id),
                                    )
                                    conn.commit()
                                    flash(f"Cliente '{nome_cli}' excluido com sucesso.", "success")
                    except Exception as exc:
                        conn.rollback()
                        flash(f"Nao foi possivel excluir o cliente: {exc}", "danger")
                return redirect(url_for("clientes"))

            else:
                nome = (request.form.get("nome") or "").strip()
                cpf = (request.form.get("cpf") or "").strip() or None
                cpf_digits = _somente_digitos(cpf) if cpf else None
                telefone = (request.form.get("telefone") or "").strip() or None
                email = (request.form.get("email") or "").strip() or None
                cep = (request.form.get("cep") or "").strip() or None
                rua = (request.form.get("rua") or "").strip() or None
                numero = (request.form.get("numero") or "").strip() or None
                complemento = (request.form.get("complemento") or "").strip() or None
                bairro = (request.form.get("bairro") or "").strip() or None
                cidade = (request.form.get("cidade") or "").strip() or None
                endereco = _montar_endereco_resumo(
                    rua, numero, complemento, bairro, cidade, request.form.get("endereco")
                )

                if not nome:
                    flash("Informe o nome completo do cliente.", "warning")
                elif cpf_digits and len(cpf_digits) != 11:
                    flash("Informe um CPF valido com 11 digitos.", "warning")
                else:
                    duplicado = False
                    if cpf_digits:
                        with conn.cursor() as cur:
                            cur.execute(
                                """
                                SELECT id FROM clientes
                                WHERE empresa_id = %s AND cpf_digits = %s;
                                """,
                                (empresa_id, cpf_digits),
                            )
                            if cur.fetchone():
                                duplicado = True

                    if duplicado:
                        flash("Ja existe um cliente com este CPF nesta empresa.", "warning")
                    else:
                        with conn.cursor() as cur:
                            cur.execute(
                                """
                                INSERT INTO clientes (
                                    empresa_id, nome, cpf, cpf_digits, telefone, email,
                                    cep, endereco, rua, numero, complemento, bairro, cidade
                                )
                                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s);
                                """,
                                (
                                    empresa_id, nome, cpf, cpf_digits, telefone, email,
                                    cep, endereco, rua, numero, complemento, bairro, cidade,
                                ),
                            )
                        conn.commit()
                        flash("Cliente cadastrado com sucesso.", "success")

                return redirect(url_for("clientes"))

        lista_clientes = []
        if empresa_id:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, nome, cpf, telefone, email, cep, endereco, rua, numero, complemento, bairro, cidade
                    FROM clientes
                    WHERE empresa_id = %s
                    ORDER BY id DESC;
                    """,
                    (empresa_id,),
                )
                lista_clientes = cur.fetchall()

        cliente_para_editar = None
        if cliente_editar_id:
            for c in lista_clientes:
                if c[0] == cliente_editar_id:
                    cliente_para_editar = c
                    break

    return render_template(
        "clientes.html",
        clientes=lista_clientes,
        cliente_para_editar=cliente_para_editar,
        active_page="clientes",
    )


@app.route("/produtos/<int:produto_id>/repor", methods=["POST"])
def repor_produto(produto_id):
    with get_db_connection() as conn:
        empresa = get_empresa_ativa(conn, session.get("empresa_id"))
        empresa_id = empresa[0] if empresa else None
        if request.method == "POST" and not empresa_id:
            flash("Selecione ou cadastre uma empresa antes de acessar esta area.", "warning")
            return redirect(url_for("empresas"))

        qtd_raw = (request.form.get("quantidade") or "").strip()
        try:
            qtd = int(qtd_raw)
        except ValueError:
            qtd = None

        if qtd is None or qtd <= 0:
            flash("Informe uma quantidade valida maior que zero para repor o estoque.", "warning")
            return redirect(url_for("produtos"))

        garantir_tabelas_base(conn)
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE produtos
                SET estoque = COALESCE(estoque, 0) + %s
                WHERE id = %s AND empresa_id = %s
                RETURNING nome, estoque;
                """,
                (qtd, produto_id, empresa_id),
            )
            row = cur.fetchone()
            if not row:
                flash("Mercadoria nao encontrada para a empresa ativa.", "warning")
                return redirect(url_for("produtos"))
            conn.commit()
            nome_prod, novo_estoque = row[0], row[1]

        flash(f"Reposicao registrada: +{qtd} un em {nome_prod} (saldo atual: {novo_estoque} un).", "success")
        return redirect(url_for("produtos"))


@app.route("/produtos", methods=["GET", "POST"])
def produtos():
    with get_db_connection() as conn:
        empresa = get_empresa_ativa(conn, session.get("empresa_id"))
        empresa_id = empresa[0] if empresa else None
        if request.method == "POST" and not empresa_id:
            flash("Selecione ou cadastre uma empresa antes de acessar esta area.", "warning")
            return redirect(url_for("empresas"))

        if request.method == "POST":
            nome = request.form.get("nome", "").strip()
            preco_raw = request.form.get("preco", "0").strip().replace(",", ".")
            estoque_raw = request.form.get("estoque", "0").strip()
            codigo = request.form.get("codigo", "").strip() or None
            categoria = request.form.get("categoria", "").strip() or None
            tipo = request.form.get("tipo", "").strip() or None

            try:
                preco = Decimal(preco_raw).quantize(Decimal("0.01"))
                estoque = int(estoque_raw)
            except (InvalidOperation, ValueError):
                preco = None
                estoque = None

            if nome and preco is not None and estoque is not None and preco >= Decimal("0.00") and estoque >= 0:
                garantir_tabelas_base(conn)
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO produtos (empresa_id, nome, preco, estoque, codigo, categoria, tipo)
                        VALUES (%s, %s, %s, %s, %s, %s, %s);
                        """,
                        (empresa_id, nome, preco, estoque, codigo, categoria, tipo),
                    )
                conn.commit()

            return redirect(url_for("produtos"))

        garantir_tabelas_base(conn)
        lista_produtos = []
        if empresa_id:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, nome, preco, estoque, codigo, categoria, tipo
                    FROM produtos
                    WHERE empresa_id = %s
                    ORDER BY id DESC;
                    """,
                    (empresa_id,),
                )
                lista_produtos = cur.fetchall()

    return render_template("produtos.html", produtos=lista_produtos, active_page="produtos")


def garantir_tabelas_base(conn):
    with conn.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS empresas (
                id SERIAL PRIMARY KEY,
                nome VARCHAR(160) NOT NULL,
                documento VARCHAR(40),
                telefone VARCHAR(40),
                email VARCHAR(120),
                ativo BOOLEAN NOT NULL DEFAULT TRUE,
                criado_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS usuarios (
                id SERIAL PRIMARY KEY,
                nome VARCHAR(120) NOT NULL,
                email VARCHAR(160) UNIQUE NOT NULL,
                senha_hash TEXT NOT NULL,
                empresa_id INTEGER REFERENCES empresas(id) ON DELETE SET NULL,
                criado_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS clientes (
                id SERIAL PRIMARY KEY,
                empresa_id INTEGER REFERENCES empresas(id) ON DELETE CASCADE,
                nome VARCHAR(160) NOT NULL,
                telefone VARCHAR(40),
                email VARCHAR(120),
                criado_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        cur.execute("ALTER TABLE clientes ADD COLUMN IF NOT EXISTS empresa_id INTEGER REFERENCES empresas(id) ON DELETE CASCADE;")
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS produtos (
                id SERIAL PRIMARY KEY,
                empresa_id INTEGER REFERENCES empresas(id) ON DELETE CASCADE,
                nome VARCHAR(160) NOT NULL,
                preco NUMERIC(12, 2) NOT NULL DEFAULT 0,
                estoque INTEGER NOT NULL DEFAULT 0,
                criado_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        cur.execute("ALTER TABLE produtos ADD COLUMN IF NOT EXISTS empresa_id INTEGER REFERENCES empresas(id) ON DELETE CASCADE;")
        cur.execute("ALTER TABLE produtos ADD COLUMN IF NOT EXISTS preco NUMERIC(12, 2) NOT NULL DEFAULT 0;")
        cur.execute("ALTER TABLE produtos ADD COLUMN IF NOT EXISTS estoque INTEGER NOT NULL DEFAULT 0;")
        cur.execute("ALTER TABLE produtos ADD COLUMN IF NOT EXISTS codigo VARCHAR(60);")
        cur.execute("ALTER TABLE produtos ADD COLUMN IF NOT EXISTS categoria VARCHAR(100);")
        cur.execute("ALTER TABLE produtos ADD COLUMN IF NOT EXISTS tipo VARCHAR(100);")


def garantir_estrutura_vendas(conn):
    garantir_tabelas_base(conn)
    with conn.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS venda_itens (
                id SERIAL PRIMARY KEY,
                venda_id INTEGER NOT NULL REFERENCES vendas(id) ON DELETE CASCADE,
                produto_id INTEGER NOT NULL REFERENCES produtos(id) ON DELETE RESTRICT,
                quantidade INTEGER NOT NULL CHECK (quantidade > 0),
                preco_unitario NUMERIC(12, 2) NOT NULL DEFAULT 0,
                subtotal NUMERIC(12, 2) NOT NULL DEFAULT 0
            );
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS vendas (
                id SERIAL PRIMARY KEY,
                empresa_id INTEGER REFERENCES empresas(id) ON DELETE CASCADE,
                cliente_id INTEGER,
                forma_pagamento VARCHAR(40) NOT NULL DEFAULT 'À vista',
                total NUMERIC(12, 2) NOT NULL DEFAULT 0,
                criado_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        cur.execute("ALTER TABLE vendas ADD COLUMN IF NOT EXISTS empresa_id INTEGER REFERENCES empresas(id) ON DELETE CASCADE;")
        cur.execute("ALTER TABLE vendas ADD COLUMN IF NOT EXISTS forma_pagamento VARCHAR(40) NOT NULL DEFAULT 'À vista';")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_vendas_empresa_id ON vendas (empresa_id, id DESC);")


@app.route("/vendas/<int:venda_id>/comprovante")
def comprovante_venda(venda_id):
    with get_db_connection() as conn:
        garantir_tabelas_base(conn)
        garantir_estrutura_vendas(conn)
        empresa = get_empresa_ativa(conn, session.get("empresa_id"))
        empresa_id = _empresa_id_seguro(empresa)
        if not empresa_id:
            flash("Selecione ou cadastre uma empresa antes de visualizar o comprovante.", "warning")
            return redirect(url_for("empresas"))

        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    v.id,
                    v.empresa_id,
                    v.cliente_id,
                    COALESCE(v.forma_pagamento, 'À vista') AS forma_pagamento,
                    v.total,
                    v.criado_em,
                    COALESCE(c.nome, 'Consumidor final') AS cliente_nome,
                    COALESCE(e.nome, 'Empresa') AS empresa_nome
                FROM vendas v
                LEFT JOIN clientes c ON c.id = v.cliente_id AND c.empresa_id = v.empresa_id
                LEFT JOIN empresas e ON e.id = v.empresa_id
                WHERE v.id = %s AND v.empresa_id = %s;
                """,
                (venda_id, empresa_id),
            )
            venda = cur.fetchone()
            if not venda:
                flash("Comprovante não encontrado para a empresa ativa.", "warning")
                return redirect(url_for("vendas"))

            cur.execute(
                """
                SELECT
                    vi.id,
                    p.nome,
                    vi.quantidade,
                    vi.preco_unitario,
                    vi.subtotal
                FROM venda_itens vi
                JOIN produtos p ON p.id = vi.produto_id
                WHERE vi.venda_id = %s
                ORDER BY vi.id ASC;
                """,
                (venda_id,),
            )
            itens = cur.fetchall()

    return render_template(
        "comprovante_venda.html",
        venda=venda,
        itens=itens,
        empresa_ativa=_formatar_empresa_ctx(empresa),
    )

@app.route("/vendas", methods=["GET", "POST"])
def vendas():
    with get_db_connection() as conn:
        garantir_tabelas_compras_financeiro(conn)
        garantir_estrutura_vendas(conn)
        empresa = get_empresa_ativa(conn, session.get("empresa_id"))
        empresa_id = _empresa_id_seguro(empresa)
        if request.method == "POST" and not empresa_id:
            flash("Selecione ou cadastre uma empresa antes de acessar Vendas.", "warning")
            return redirect(url_for("empresas"))

        erro_venda = None

        if request.method == "POST":
            cliente_raw = request.form.get("cliente_id", "").strip()
            produtos_raw = request.form.getlist("produto_id")
            qtds_raw = request.form.getlist("quantidade")
            forma_pagamento = request.form.get("forma_pagamento", "À vista").strip() or "À vista"

            try:
                cliente_id = int(cliente_raw) if cliente_raw else None
            except ValueError:
                cliente_id = None

            itens_agrupados = {}
            erro_validacao_itens = False
            for idx, p_raw in enumerate(produtos_raw):
                p_str = (p_raw or "").strip()
                q_str = (qtds_raw[idx] if idx < len(qtds_raw) else "1").strip()
                if not p_str and not q_str:
                    continue
                try:
                    pid = int(p_str)
                    qtd = int(q_str)
                except ValueError:
                    erro_validacao_itens = True
                    break
                if pid <= 0 or qtd <= 0:
                    erro_validacao_itens = True
                    break
                itens_agrupados[pid] = itens_agrupados.get(pid, 0) + qtd

            if erro_validacao_itens or not itens_agrupados:
                erro_venda = "Selecione ao menos uma mercadoria válida e informe quantidade maior que zero."
            else:
                try:
                    with conn.cursor() as cur:
                        itens_resolvidos = []
                        total_venda = Decimal("0.00")

                        for pid, qtd in itens_agrupados.items():
                            cur.execute(
                                "SELECT id, nome, preco, estoque FROM produtos WHERE id = %s AND empresa_id = %s FOR UPDATE;",
                                (pid, empresa_id),
                            )
                            prod = cur.fetchone()
                            if not prod:
                                erro_venda = "Uma das mercadorias selecionadas não foi encontrada para a empresa ativa."
                                break
                            if int(prod[3]) < qtd:
                                erro_venda = f"Estoque insuficiente para {prod[1]} (disponível: {prod[3]} un., solicitado: {qtd} un.)."
                                break

                            preco_unit = Decimal(str(prod[2] or "0.00"))
                            subtotal = (preco_unit * Decimal(qtd)).quantize(Decimal("0.01"))
                            total_venda += subtotal
                            itens_resolvidos.append(
                                {
                                    "id": prod[0],
                                    "nome": prod[1],
                                    "qtd": qtd,
                                    "preco_unit": preco_unit,
                                    "subtotal": subtotal,
                                }
                            )

                        if erro_venda:
                            conn.rollback()
                        else:
                            total_venda = total_venda.quantize(Decimal("0.01"))
                            cliente_nome = "Consumidor final"
                            if cliente_id is not None:
                                cur.execute(
                                    "SELECT nome FROM clientes WHERE id = %s AND empresa_id = %s;",
                                    (cliente_id, empresa_id),
                                )
                                cli_row = cur.fetchone()
                                if cli_row:
                                    cliente_nome = cli_row[0]
                                else:
                                    cliente_id = None

                            cur.execute(
                                """
                                INSERT INTO vendas (empresa_id, cliente_id, forma_pagamento, total)
                                VALUES (%s, %s, %s, %s)
                                RETURNING id;
                                """,
                                (empresa_id, cliente_id, forma_pagamento, total_venda),
                            )
                            venda_id = cur.fetchone()[0]

                            resumo_itens = []
                            for item in itens_resolvidos:
                                cur.execute(
                                    "UPDATE produtos SET estoque = estoque - %s WHERE id = %s AND empresa_id = %s;",
                                    (item["qtd"], item["id"], empresa_id),
                                )
                                cur.execute(
                                    """
                                    INSERT INTO venda_itens (venda_id, produto_id, quantidade, preco_unitario, subtotal)
                                    VALUES (%s, %s, %s, %s, %s);
                                    """,
                                    (venda_id, item["id"], item["qtd"], item["preco_unit"], item["subtotal"]),
                                )
                                resumo_itens.append(f"{item['nome']} ({item['qtd']}x)")

                            descricao_itens = ", ".join(resumo_itens)
                            cur.execute(
                                """
                                INSERT INTO lancamentos_financeiros (
                                    empresa_id, tipo, origem, referencia_id,
                                    descricao, forma_pagamento, valor, status, pago_em
                                )
                                VALUES (%s, 'entrada', 'venda', %s, %s, %s, %s, 'Pago', CURRENT_TIMESTAMP);
                                """,
                                (
                                    empresa_id,
                                    venda_id,
                                    f"Venda #{venda_id} - {descricao_itens} - {cliente_nome}",
                                    forma_pagamento,
                                    total_venda,
                                ),
                            )

                    if not erro_venda:
                        conn.commit()
                        flash(
                            f"Venda #{venda_id} confirmada ({descricao_itens}) — Total: R$ {total_venda:.2f}.",
                            "success",
                        )
                        return redirect(url_for("comprovante_venda", venda_id=venda_id))
                except Exception as exc:
                    conn.rollback()
                    erro_venda = f"Erro ao registrar venda: {exc}"

        clientes_lista = []
        produtos_lista = []
        vendas_lista = []

        if empresa_id:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, nome FROM clientes WHERE empresa_id = %s ORDER BY nome ASC;",
                    (empresa_id,),
                )
                clientes_lista = cur.fetchall()
                cur.execute(
                    "SELECT id, nome, preco, estoque, codigo FROM produtos WHERE empresa_id = %s ORDER BY nome ASC;",
                    (empresa_id,),
                )
                produtos_lista = cur.fetchall()
                cur.execute(
                    """
                    SELECT
                        v.id,
                        v.total,
                        v.criado_em,
                        COALESCE(c.nome, 'Consumidor final') AS cliente_nome,
                        COALESCE(v.forma_pagamento, 'À vista') AS forma_pagamento,
                        COALESCE(
                            string_agg(
                                p.nome || ' (' || vi.quantidade || 'x)',
                                ', ' ORDER BY vi.id ASC
                            ),
                            ''
                        ) AS itens_resumo
                    FROM vendas v
                    LEFT JOIN clientes c ON c.id = v.cliente_id AND c.empresa_id = v.empresa_id
                    LEFT JOIN venda_itens vi ON vi.venda_id = v.id
                    LEFT JOIN produtos p ON p.id = vi.produto_id
                    WHERE v.empresa_id = %s
                    GROUP BY v.id, v.total, v.criado_em, c.nome, v.forma_pagamento
                    ORDER BY v.id DESC;
                    """,
                    (empresa_id,),
                )
                vendas_lista = cur.fetchall()

    return render_template(
        "vendas.html",
        clientes=clientes_lista,
        produtos=produtos_lista,
        vendas=vendas_lista,
        erro_venda=erro_venda,
        active_page="vendas",
    )


@app.route("/dashboard")
def dashboard():
    from datetime import date, datetime

    def _fmt_brl(valor):
        try:
            q = Decimal(str(valor or "0.00")).quantize(Decimal("0.01"))
        except Exception:
            q = Decimal("0.00")
        s = f"{q:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        return f"R$ {s}"

    hoje = date.today()
    meses_pt = ["Jan", "Fev", "Mar", "Abr", "Mai", "Jun", "Jul", "Ago", "Set", "Out", "Nov", "Dez"]

    empresa = None
    empresa_id = None
    usuario_logado = session.get("usuario") or session.get("user") or None

    kpis = {
        "faturamento_mes": "R$ 0,00",
        "tendencia_mes": "Mês atual",
        "ticket_medio": "R$ 0,00",
        "tendencia_ticket": "Por venda",
        "vendas_hoje": 0,
        "valor_hoje": "R$ 0,00",
        "a_receber": "R$ 0,00",
        "qtd_pendentes": 0,
        "total_clientes": 0,
        "total_produtos": 0,
        "total_vendas": 0,
        "receita_total": "R$ 0,00",
    }
    dist = {"clientes": 0, "produtos": 0, "vendas": 0, "total_itens": 0}
    vendas_recentes = []
    alertas_estoque = []
    recentes_clientes = []
    serie_mensal = []

    try:
        with get_db_connection() as conn:
            garantir_tabelas_base(conn)
            garantir_estrutura_vendas(conn)
            try:
                garantir_tabelas_compras_financeiro(conn)
            except Exception:
                conn.rollback()

            empresa = get_empresa_ativa(conn, session.get("empresa_id"))
            empresa_id = _empresa_id_seguro(empresa)

            if empresa_id:
                with conn.cursor() as cur:
                    cur.execute("SELECT COUNT(*) FROM clientes WHERE empresa_id = %s;", (empresa_id,))
                    total_cli = int(cur.fetchone()[0] or 0)

                    cur.execute("SELECT COUNT(*) FROM produtos WHERE empresa_id = %s;", (empresa_id,))
                    total_prod = int(cur.fetchone()[0] or 0)

                    cur.execute(
                        "SELECT COUNT(*), COALESCE(SUM(total), 0) FROM vendas WHERE empresa_id = %s;",
                        (empresa_id,),
                    )
                    row_v = cur.fetchone()
                    total_vendas = int(row_v[0] or 0)
                    receita_total_dec = Decimal(str(row_v[1] or "0.00"))

                    ticket_dec = (
                        (receita_total_dec / Decimal(total_vendas)).quantize(Decimal("0.01"))
                        if total_vendas > 0
                        else Decimal("0.00")
                    )

                    cur.execute(
                        """
                        SELECT COUNT(*), COALESCE(SUM(total), 0)
                        FROM vendas
                        WHERE empresa_id = %s
                          AND criado_em::date = CURRENT_DATE;
                        """,
                        (empresa_id,),
                    )
                    row_hoje = cur.fetchone()
                    vendas_hoje = int(row_hoje[0] or 0)
                    valor_hoje_dec = Decimal(str(row_hoje[1] or "0.00"))

                    cur.execute(
                        """
                        SELECT COALESCE(SUM(total), 0)
                        FROM vendas
                        WHERE empresa_id = %s
                          AND date_trunc('month', criado_em) = date_trunc('month', CURRENT_DATE);
                        """,
                        (empresa_id,),
                    )
                    fat_mes_dec = Decimal(str(cur.fetchone()[0] or "0.00"))

                    a_receber_dec = Decimal("0.00")
                    qtd_pendentes = 0
                    try:
                        cur.execute(
                            """
                            SELECT COUNT(*), COALESCE(SUM(valor), 0)
                            FROM lancamentos_financeiros
                            WHERE empresa_id = %s
                              AND lower(COALESCE(tipo, '')) = 'entrada'
                              AND lower(COALESCE(status, '')) != 'pago';
                            """,
                            (empresa_id,),
                        )
                        row_pend = cur.fetchone()
                        qtd_pendentes = int(row_pend[0] or 0)
                        a_receber_dec = Decimal(str(row_pend[1] or "0.00"))
                    except Exception:
                        conn.rollback()

                    kpis.update({
                        "faturamento_mes": _fmt_brl(fat_mes_dec),
                        "tendencia_mes": f"{meses_pt[hoje.month - 1]}/{hoje.year}",
                        "ticket_medio": _fmt_brl(ticket_dec),
                        "tendencia_ticket": f"Em {total_vendas} venda(s)",
                        "vendas_hoje": vendas_hoje,
                        "valor_hoje": _fmt_brl(valor_hoje_dec),
                        "a_receber": _fmt_brl(a_receber_dec),
                        "qtd_pendentes": qtd_pendentes,
                        "total_clientes": total_cli,
                        "total_produtos": total_prod,
                        "total_vendas": total_vendas,
                        "receita_total": _fmt_brl(receita_total_dec),
                    })

                    soma_modulos = total_cli + total_prod + total_vendas
                    if soma_modulos > 0:
                        p_cli = round(total_cli * 100 / soma_modulos)
                        p_prod = round(total_prod * 100 / soma_modulos)
                        p_ven = max(0, 100 - p_cli - p_prod)
                        dist = {
                            "clientes": p_cli,
                            "produtos": p_prod,
                            "vendas": p_ven,
                            "total_itens": soma_modulos,
                        }

                    cur.execute(
                        """
                        SELECT
                            v.id,
                            COALESCE(c.nome, 'Consumidor final') AS cliente_nome,
                            v.total,
                            COALESCE(v.forma_pagamento, 'À vista') AS forma_pagamento
                        FROM vendas v
                        LEFT JOIN clientes c ON c.id = v.cliente_id AND c.empresa_id = v.empresa_id
                        WHERE v.empresa_id = %s
                        ORDER BY v.id DESC
                        LIMIT 6;
                        """,
                        (empresa_id,),
                    )
                    for r in cur.fetchall():
                        vendas_recentes.append({
                            "id": r[0],
                            "cliente_nome": r[1],
                            "valor_formatado": _fmt_brl(r[2]),
                            "status": "paga",
                        })

                    cur.execute(
                        """
                        SELECT nome, estoque
                        FROM produtos
                        WHERE empresa_id = %s
                          AND COALESCE(estoque, 0) <= 5
                        ORDER BY estoque ASC, nome ASC
                        LIMIT 6;
                        """,
                        (empresa_id,),
                    )
                    for r in cur.fetchall():
                        alertas_estoque.append({
                            "nome": r[0],
                            "estoque": int(r[1] or 0),
                        })

                    try:
                        cur.execute(
                            """
                            SELECT nome, telefone, email, criado_em
                            FROM clientes
                            WHERE empresa_id = %s
                            ORDER BY id DESC
                            LIMIT 6;
                            """,
                            (empresa_id,),
                        )
                        for r in cur.fetchall():
                            dt_str = "-"
                            if isinstance(r[3], datetime):
                                dt_str = r[3].strftime("%d/%m/%Y")
                            elif isinstance(r[3], date):
                                dt_str = r[3].strftime("%d/%m/%Y")
                            elif r[3]:
                                dt_str = str(r[3])[:10]
                            recentes_clientes.append({
                                "nome": r[0],
                                "telefone": r[1],
                                "email": r[2],
                                "criado_em": dt_str,
                            })
                    except Exception:
                        conn.rollback()
                        cur.execute(
                            """
                            SELECT nome
                            FROM clientes
                            WHERE empresa_id = %s
                            ORDER BY id DESC
                            LIMIT 6;
                            """,
                            (empresa_id,),
                        )
                        for r in cur.fetchall():
                            recentes_clientes.append({
                                "nome": r[0],
                                "telefone": "-",
                                "email": None,
                                "criado_em": "-",
                            })

                    cur.execute(
                        """
                        SELECT
                            date_trunc('month', criado_em) AS mes_ref,
                            COALESCE(SUM(total), 0) AS total_mes
                        FROM vendas
                        WHERE empresa_id = %s
                          AND criado_em >= date_trunc('month', CURRENT_DATE) - INTERVAL '5 months'
                        GROUP BY 1
                        ORDER BY 1 ASC;
                        """,
                        (empresa_id,),
                    )
                    mapa_meses = {}
                    for m_ref, m_tot in cur.fetchall():
                        if isinstance(m_ref, (datetime, date)):
                            chave = (m_ref.year, m_ref.month)
                            mapa_meses[chave] = Decimal(str(m_tot or "0.00"))

                    serie_bruta = []
                    ano_cur = hoje.year
                    mes_cur = hoje.month
                    for offset in range(5, -1, -1):
                        total_meses = (ano_cur * 12 + (mes_cur - 1)) - offset
                        a = total_meses // 12
                        m = (total_meses % 12) + 1
                        val = mapa_meses.get((a, m), Decimal("0.00"))
                        serie_bruta.append({
                            "mes": meses_pt[m - 1],
                            "valor": float(val),
                        })

                    maior_val = max([item["valor"] for item in serie_bruta] or [0.0])
                    for item in serie_bruta:
                        if maior_val > 0:
                            # Mapeia de y=150 (0) até y=35 (máximo)
                            y_pos = round(150 - ((item["valor"] / maior_val) * 115))
                        else:
                            y_pos = 150
                        serie_mensal.append({
                            "mes": item["mes"],
                            "valor": item["valor"],
                            "y": y_pos,
                        })
    except Exception as exc:
        flash(f"Não foi possível carregar todos os indicadores: {exc}", "warning")

    return render_template(
        "dashboard.html",
        empresa_ativa=_formatar_empresa_ctx(empresa),
        usuario_logado=usuario_logado,
        data_atual=hoje.strftime("%d/%m/%Y"),
        kpis=kpis,
        dist=dist,
        recentes_vendas=vendas_recentes,
        alertas_estoque=alertas_estoque,
        recentes_clientes=recentes_clientes,
        serie_mensal=serie_mensal,
    )
@app.route("/empresas/cadastrar", methods=["GET", "POST"])
def cadastrar_empresa():
    _garantir_colunas_empresas()
    erro = None

    if request.method == "POST":
        nome = (request.form.get("nome") or "").strip()
        documento = (request.form.get("documento") or "").strip()
        senha = request.form.get("senha") or ""
        status = (request.form.get("status") or "Ativa").strip()
        nome_fantasia = (request.form.get("nome_fantasia") or "").strip() or None
        inscricao_estadual = (request.form.get("inscricao_estadual") or "").strip() or None
        inscricao_municipal = (request.form.get("inscricao_municipal") or "").strip() or None
        regime_tributario = (request.form.get("regime_tributario") or "").strip() or None
        telefone = (request.form.get("telefone") or "").strip() or None
        email = (request.form.get("email") or "").strip() or None
        responsavel = (request.form.get("responsavel") or "").strip() or None
        cep = (request.form.get("cep") or "").strip() or None
        rua = (request.form.get("rua") or "").strip() or None
        numero = (request.form.get("numero") or "").strip() or None
        complemento = (request.form.get("complemento") or "").strip() or None
        bairro = (request.form.get("bairro") or "").strip() or None
        cidade = (request.form.get("cidade") or "").strip() or None
        observacoes = (request.form.get("observacoes") or "").strip() or None
        doc_digits = _somente_digitos(documento)

        if not nome:
            erro = "Informe o nome da empresa."
        elif len(doc_digits) not in (11, 14):
            erro = "Informe um CPF (11 digitos) ou CNPJ (14 digitos) valido."
        elif len(senha) < 4:
            erro = "A senha da empresa deve ter pelo menos 4 caracteres."
        else:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT id FROM empresas WHERE doc_digits = %s;", (doc_digits,))
                    if cur.fetchone():
                        erro = "Ja existe uma empresa cadastrada com esse CPF/CNPJ."
                    else:
                        senha_hash = generate_password_hash(senha)
                        cur.execute(
                            """
                            INSERT INTO empresas (
                                nome, documento, doc_digits, senha_hash, status,
                                nome_fantasia, inscricao_estadual, inscricao_municipal, regime_tributario,
                                telefone, email, responsavel,
                                cep, rua, numero, complemento, bairro, cidade, observacoes
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                            RETURNING id;
                            """,
                            (
                                nome, documento, doc_digits, senha_hash, status,
                                nome_fantasia, inscricao_estadual, inscricao_municipal, regime_tributario,
                                telefone, email, responsavel,
                                cep, rua, numero, complemento, bairro, cidade, observacoes,
                            ),
                        )
                        nova_id = cur.fetchone()[0]
                conn.commit()
            if not erro:
                _marcar_empresa_autenticada(nova_id)
                _vincular_empresa_a_conta(nova_id)
                flash(f"Empresa '{nome}' cadastrada e aberta na sua sessao.", "success")
                return redirect(url_for("dashboard"))

    return render_template("cadastrar_empresa.html", erro=erro, form_data=request.form, active_page="cadastrar_empresa")


@app.route("/empresas/sair", methods=["GET", "POST"])
def sair_empresa():
    if not session.get("usuario_id"):
        flash("Faça login para acessar o sistema.", "warning")
        return redirect(url_for("auth.login"))

    session.pop("empresa_id", None)
    session.pop("empresa_nome", None)
    flash("Você saiu da empresa ativa. Selecione ou cadastre uma empresa para continuar.", "info")
    return redirect(url_for("empresas"))


@app.route("/empresas", methods=["GET", "POST"])
def empresas():
    _garantir_colunas_empresas()
    acao = (request.form.get("acao") or "entrar").strip().lower()
    erro = None
    empresa_login_id = request.args.get("entrar", type=int)
    empresa_editar_id = request.args.get("editar", type=int)

    if request.method == "POST":
        if acao == "cadastrar":
            return redirect(url_for("cadastrar_empresa"))

        elif acao == "entrar":
            emp_id_form = request.form.get("empresa_id", type=int)
            documento_login = (request.form.get("documento_login") or "").strip()
            senha_login = request.form.get("senha_login") or ""
            doc_digits_login = _somente_digitos(documento_login)
            empresa_login_id = emp_id_form

            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    if emp_id_form:
                        cur.execute(
                            "SELECT id, nome, doc_digits, senha_hash FROM empresas WHERE id = %s;",
                            (emp_id_form,),
                        )
                    else:
                        cur.execute(
                            "SELECT id, nome, doc_digits, senha_hash FROM empresas WHERE doc_digits = %s;",
                            (doc_digits_login,),
                        )
                    emp_row = cur.fetchone()

            if not emp_row:
                erro = "Empresa nao encontrada."
            elif emp_id_form and doc_digits_login and emp_row[2] != doc_digits_login:
                erro = "O CPF/CNPJ informado nao corresponde a esta empresa."
            elif not emp_row[3] or not check_password_hash(emp_row[3], senha_login):
                erro = "CPF/CNPJ ou senha incorretos para esta empresa."
            else:
                _marcar_empresa_autenticada(emp_row[0])
                _vincular_empresa_a_conta(emp_row[0])
                flash(f"Acesso liberado na empresa '{emp_row[1]}'.", "success")
                return redirect(url_for("dashboard"))

        elif acao == "ativar_sessao":
            emp_id_form = request.form.get("empresa_id", type=int)
            if emp_id_form and emp_id_form in _empresas_autenticadas_set():
                session["empresa_id"] = int(emp_id_form)
                flash("Sessao alternada para a empresa ja autenticada.", "success")
                return redirect(url_for("dashboard"))
            empresa_login_id = emp_id_form
            erro = "Informe CPF/CNPJ e senha para entrar nesta empresa."

        elif acao == "editar":
            emp_id_form = request.form.get("empresa_id", type=int)
            nome = (request.form.get("nome") or "").strip()
            documento = (request.form.get("documento") or "").strip()
            status = (request.form.get("status") or "Ativa").strip()
            nova_senha = request.form.get("senha") or ""
            nome_fantasia = (request.form.get("nome_fantasia") or "").strip() or None
            inscricao_estadual = (request.form.get("inscricao_estadual") or "").strip() or None
            inscricao_municipal = (request.form.get("inscricao_municipal") or "").strip() or None
            regime_tributario = (request.form.get("regime_tributario") or "").strip() or None
            telefone = (request.form.get("telefone") or "").strip() or None
            email = (request.form.get("email") or "").strip() or None
            responsavel = (request.form.get("responsavel") or "").strip() or None
            cep = (request.form.get("cep") or "").strip() or None
            rua = (request.form.get("rua") or "").strip() or None
            numero = (request.form.get("numero") or "").strip() or None
            complemento = (request.form.get("complemento") or "").strip() or None
            bairro = (request.form.get("bairro") or "").strip() or None
            cidade = (request.form.get("cidade") or "").strip() or None
            observacoes = (request.form.get("observacoes") or "").strip() or None
            doc_digits = _somente_digitos(documento)
            empresa_editar_id = emp_id_form

            if not emp_id_form:
                erro = "Empresa invalida para edicao."
            elif not nome:
                erro = "Informe o nome da empresa."
            elif len(doc_digits) not in (11, 14):
                erro = "Informe um CPF (11 digitos) ou CNPJ (14 digitos) valido."
            elif nova_senha and len(nova_senha) < 4:
                erro = "A nova senha da empresa deve ter pelo menos 4 caracteres."
            else:
                with get_db_connection() as conn:
                    with conn.cursor() as cur:
                        cur.execute("SELECT id FROM empresas WHERE id = %s;", (emp_id_form,))
                        if not cur.fetchone():
                            erro = "Empresa nao encontrada."
                        else:
                            cur.execute(
                                "SELECT id FROM empresas WHERE doc_digits = %s AND id <> %s;",
                                (doc_digits, emp_id_form),
                            )
                            if cur.fetchone():
                                erro = "Ja existe outra empresa cadastrada com esse CPF/CNPJ."
                            else:
                                if nova_senha:
                                    senha_hash = generate_password_hash(nova_senha)
                                    cur.execute(
                                        """
                                        UPDATE empresas
                                           SET nome = %s,
                                               documento = %s,
                                               doc_digits = %s,
                                               status = %s,
                                               senha_hash = %s,
                                               nome_fantasia = %s,
                                               inscricao_estadual = %s,
                                               inscricao_municipal = %s,
                                               regime_tributario = %s,
                                               telefone = %s,
                                               email = %s,
                                               responsavel = %s,
                                               cep = %s,
                                               rua = %s,
                                               numero = %s,
                                               complemento = %s,
                                               bairro = %s,
                                               cidade = %s,
                                               observacoes = %s
                                         WHERE id = %s;
                                        """,
                                        (
                                            nome, documento, doc_digits, status, senha_hash,
                                            nome_fantasia, inscricao_estadual, inscricao_municipal, regime_tributario,
                                            telefone, email, responsavel,
                                            cep, rua, numero, complemento, bairro, cidade, observacoes,
                                            emp_id_form,
                                        ),
                                    )
                                else:
                                    cur.execute(
                                        """
                                        UPDATE empresas
                                           SET nome = %s,
                                               documento = %s,
                                               doc_digits = %s,
                                               status = %s,
                                               nome_fantasia = %s,
                                               inscricao_estadual = %s,
                                               inscricao_municipal = %s,
                                               regime_tributario = %s,
                                               telefone = %s,
                                               email = %s,
                                               responsavel = %s,
                                               cep = %s,
                                               rua = %s,
                                               numero = %s,
                                               complemento = %s,
                                               bairro = %s,
                                               cidade = %s,
                                               observacoes = %s
                                         WHERE id = %s;
                                        """,
                                        (
                                            nome, documento, doc_digits, status,
                                            nome_fantasia, inscricao_estadual, inscricao_municipal, regime_tributario,
                                            telefone, email, responsavel,
                                            cep, rua, numero, complemento, bairro, cidade, observacoes,
                                            emp_id_form,
                                        ),
                                    )
                    if not erro:
                        conn.commit()
                if not erro:
                    flash(f"Empresa '{nome}' atualizada com sucesso.", "success")
                    return redirect(url_for("empresas"))

        elif acao == "excluir":
            emp_id_form = request.form.get("empresa_id", type=int)
            if not emp_id_form:
                erro = "Empresa invalida para exclusao."
            else:
                try:
                    with get_db_connection() as conn:
                        with conn.cursor() as cur:
                            cur.execute("SELECT nome FROM empresas WHERE id = %s;", (emp_id_form,))
                            row_emp = cur.fetchone()
                            if not row_emp:
                                erro = "Empresa nao encontrada."
                            else:
                                nome_excluida = row_emp[0]
                                for tbl_check in ("clientes", "produtos", "vendas", "financeiro", "usuario_empresas", "conta_empresas"):
                                    cur.execute("SELECT to_regclass(%s);", (f"public.{tbl_check}",))
                                    reg = cur.fetchone()
                                    if reg and reg[0]:
                                        cur.execute(
                                            """
                                            SELECT 1 FROM information_schema.columns
                                            WHERE table_schema = 'public' AND table_name = %s AND column_name = 'empresa_id'
                                            LIMIT 1;
                                            """,
                                            (tbl_check,),
                                        )
                                        if cur.fetchone():
                                            cur.execute(f"DELETE FROM {tbl_check} WHERE empresa_id = %s;", (emp_id_form,))
                                cur.execute("DELETE FROM empresas WHERE id = %s;", (emp_id_form,))
                        if not erro:
                            conn.commit()
                except Exception as exc:
                    erro = f"Nao foi possivel excluir a empresa: {exc}"

                if not erro:
                    auth_set = set(_empresas_autenticadas_set())
                    auth_set.discard(emp_id_form)
                    session["empresas_autenticadas"] = sorted(auth_set)

                    sess_set = set(session.get("empresas_sessao", []))
                    sess_set.discard(emp_id_form)
                    session["empresas_sessao"] = sorted(sess_set)

                    if session.get("empresa_id") == emp_id_form:
                        if auth_set:
                            session["empresa_id"] = sorted(auth_set)[0]
                        else:
                            session.pop("empresa_id", None)

                    flash(f"Empresa '{nome_excluida}' excluida com sucesso.", "success")
                    return redirect(url_for("empresas"))

    auth_ids = _empresas_visiveis_ids()
    empresa_atual_id = session.get("empresa_id")
    empresas_fmt = []
    empresa_para_login = None
    empresa_para_editar = None

    if auth_ids:
        placeholders = ",".join(["%s"] * len(auth_ids))
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT id, nome, documento, doc_digits, status, criado_em,
                           nome_fantasia, inscricao_estadual, inscricao_municipal, regime_tributario,
                           telefone, email, responsavel,
                           cep, rua, numero, complemento, bairro, cidade, observacoes
                      FROM empresas
                     WHERE id IN ({placeholders})
                     ORDER BY id DESC;
                    """,
                    tuple(auth_ids),
                )
                lista_empresas = cur.fetchall()

        for e in lista_empresas:
            item = {
                "id": e[0],
                "nome": e[1],
                "documento": e[2] or e[3] or "",
                "status": e[4],
                "criado_em": e[5],
                "nome_fantasia": e[6] or "",
                "inscricao_estadual": e[7] or "",
                "inscricao_municipal": e[8] or "",
                "regime_tributario": e[9] or "",
                "telefone": e[10] or "",
                "email": e[11] or "",
                "responsavel": e[12] or "",
                "cep": e[13] or "",
                "rua": e[14] or "",
                "numero": e[15] or "",
                "complemento": e[16] or "",
                "bairro": e[17] or "",
                "cidade": e[18] or "",
                "observacoes": e[19] or "",
                "autenticada": True,
                "ativa": empresa_atual_id == e[0],
            }
            empresas_fmt.append(item)
            if empresa_login_id and e[0] == empresa_login_id:
                empresa_para_login = item
            if empresa_editar_id and e[0] == empresa_editar_id:
                empresa_para_editar = item

    return render_template(
        "empresas.html",
        pagina="empresas",
        empresas=empresas_fmt,
        erro=erro,
        empresa_para_login=empresa_para_login,
        empresa_para_editar=empresa_para_editar,
    )


try:
    from auth_routes import auth_bp
    app.register_blueprint(auth_bp)
except Exception as _auth_err:
    app.logger.warning("Nao foi possivel registrar auth_bp: %s", _auth_err)



def _empresa_id_seguro(empresa):
    if isinstance(empresa, dict):
        val = empresa.get("id")
        return int(val) if val is not None else None
    if isinstance(empresa, (tuple, list)) and len(empresa) > 0:
        return int(empresa[0]) if empresa[0] is not None else None
    return None


def garantir_tabelas_compras_financeiro(conn):
    garantir_tabelas_base(conn)
    with conn.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS compras (
                id SERIAL PRIMARY KEY,
                empresa_id INTEGER NOT NULL REFERENCES empresas(id) ON DELETE CASCADE,
                produto_id INTEGER NOT NULL REFERENCES produtos(id),
                fornecedor VARCHAR(140),
                quantidade INTEGER NOT NULL CHECK (quantidade > 0),
                custo_unitario NUMERIC(12, 2) NOT NULL CHECK (custo_unitario >= 0),
                valor_total NUMERIC(12, 2) NOT NULL CHECK (valor_total >= 0),
                forma_pagamento VARCHAR(40) NOT NULL DEFAULT 'Dinheiro',
                status_pagamento VARCHAR(20) NOT NULL DEFAULT 'Pendente',
                status VARCHAR(20) NOT NULL DEFAULT 'Concluida',
                criado_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        cur.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_compras_empresa_id
            ON compras (empresa_id, id DESC);
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS lancamentos_financeiros (
                id SERIAL PRIMARY KEY,
                empresa_id INTEGER NOT NULL REFERENCES empresas(id) ON DELETE CASCADE,
                tipo VARCHAR(15) NOT NULL CHECK (tipo IN ('entrada', 'saida')),
                origem VARCHAR(30) NOT NULL DEFAULT 'manual',
                referencia_id INTEGER,
                descricao VARCHAR(180) NOT NULL,
                forma_pagamento VARCHAR(40) NOT NULL DEFAULT 'Dinheiro',
                valor NUMERIC(12, 2) NOT NULL CHECK (valor >= 0),
                status VARCHAR(20) NOT NULL DEFAULT 'Pendente' CHECK (status IN ('Pendente', 'Pago', 'Cancelado')),
                vencimento DATE,
                pago_em TIMESTAMP,
                criado_em TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        cur.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_lancamentos_empresa_id
            ON lancamentos_financeiros (empresa_id, id DESC);
            """
        )


@app.route("/compras", methods=["GET", "POST"])
def compras():
    with get_db_connection() as conn:
        garantir_tabelas_compras_financeiro(conn)
        empresa = get_empresa_ativa(conn, session.get("empresa_id"))
        empresa_id = _empresa_id_seguro(empresa)
        if not empresa_id:
            flash("Selecione ou cadastre uma empresa antes de acessar Compras.", "warning")
            return redirect(url_for("empresas"))

        if request.method == "POST":
            produto_raw = request.form.get("produto_id", "").strip()
            qtd_raw = request.form.get("quantidade", "").strip()
            custo_raw = request.form.get("custo_unitario", "0").strip().replace(",", ".")
            fornecedor = request.form.get("fornecedor", "").strip() or "Fornecedor nao informado"
            forma_pagamento = request.form.get("forma_pagamento", "Dinheiro").strip() or "Dinheiro"
            status_pagamento = request.form.get("status_pagamento", "Pendente").strip()
            if status_pagamento not in ("Pendente", "Pago"):
                status_pagamento = "Pendente"

            try:
                produto_id = int(produto_raw)
                quantidade = int(qtd_raw)
                custo_unitario = Decimal(custo_raw).quantize(Decimal("0.01"))
            except (InvalidOperation, ValueError):
                produto_id = None
                quantidade = None
                custo_unitario = None

            if not produto_id or not quantidade or quantidade <= 0 or custo_unitario is None or custo_unitario < Decimal("0.00"):
                flash("Informe um produto valido, quantidade maior que zero e custo valido.", "error")
                return redirect(url_for("compras"))

            valor_total = (custo_unitario * Decimal(quantidade)).quantize(Decimal("0.01"))
            pago_em_sql = "CURRENT_TIMESTAMP" if status_pagamento == "Pago" else "NULL"

            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT id, nome FROM produtos WHERE id = %s AND empresa_id = %s FOR UPDATE;",
                        (produto_id, empresa_id),
                    )
                    prod = cur.fetchone()
                    if not prod:
                        flash("Produto nao encontrado para a empresa ativa.", "error")
                        return redirect(url_for("compras"))

                    nome_produto = prod[1]

                    cur.execute(
                        """
                        INSERT INTO compras (
                            empresa_id, produto_id, fornecedor, quantidade,
                            custo_unitario, valor_total, forma_pagamento,
                            status_pagamento, status
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'Concluida')
                        RETURNING id;
                        """,
                        (
                            empresa_id,
                            produto_id,
                            fornecedor,
                            quantidade,
                            custo_unitario,
                            valor_total,
                            forma_pagamento,
                            status_pagamento,
                        ),
                    )
                    compra_id = cur.fetchone()[0]

                    cur.execute(
                        """
                        UPDATE produtos
                        SET estoque = estoque + %s
                        WHERE id = %s AND empresa_id = %s;
                        """,
                        (quantidade, produto_id, empresa_id),
                    )

                    cur.execute(
                        f"""
                        INSERT INTO lancamentos_financeiros (
                            empresa_id, tipo, origem, referencia_id,
                            descricao, forma_pagamento, valor, status, pago_em
                        )
                        VALUES (%s, 'saida', 'compra', %s, %s, %s, %s, %s, {pago_em_sql});
                        """,
                        (
                            empresa_id,
                            compra_id,
                            f"Compra #{compra_id} - {nome_produto} ({quantidade}x)",
                            forma_pagamento,
                            valor_total,
                            status_pagamento,
                        ),
                    )

                conn.commit()
                flash(f"Compra #{compra_id} registrada: +{quantidade} un. em {nome_produto}.", "success")
            except Exception as exc:
                conn.rollback()
                flash(f"Erro ao registrar compra: {exc}", "error")

            return redirect(url_for("compras"))

        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, nome, estoque FROM produtos WHERE empresa_id = %s ORDER BY nome ASC;",
                (empresa_id,),
            )
            produtos_lista = cur.fetchall()

            cur.execute(
                """
                SELECT
                    c.id,
                    c.criado_em,
                    p.nome,
                    c.fornecedor,
                    c.quantidade,
                    c.custo_unitario,
                    c.valor_total,
                    c.forma_pagamento,
                    c.status_pagamento,
                    c.status
                FROM compras c
                JOIN produtos p ON p.id = c.produto_id AND p.empresa_id = c.empresa_id
                WHERE c.empresa_id = %s
                ORDER BY c.id DESC;
                """,
                (empresa_id,),
            )
            compras_lista = cur.fetchall()

    return render_template(
        "compras.html",
        active_page="compras",
        produtos=produtos_lista,
        compras=compras_lista,
    )


@app.route("/compras/<int:compra_id>/cancelar", methods=["POST"])
def cancelar_compra(compra_id):
    with get_db_connection() as conn:
        garantir_tabelas_compras_financeiro(conn)
        empresa = get_empresa_ativa(conn, session.get("empresa_id"))
        empresa_id = _empresa_id_seguro(empresa)
        if not empresa_id:
            flash("Selecione ou cadastre uma empresa antes de continuar.", "warning")
            return redirect(url_for("empresas"))

        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, produto_id, quantidade, status
                    FROM compras
                    WHERE id = %s AND empresa_id = %s
                    FOR UPDATE;
                    """,
                    (compra_id, empresa_id),
                )
                compra = cur.fetchone()
                if not compra:
                    flash("Compra nao encontrada para a empresa ativa.", "error")
                    return redirect(url_for("compras"))

                if compra[3] == "Cancelada":
                    flash("Esta compra ja esta cancelada.", "warning")
                    return redirect(url_for("compras"))

                produto_id = compra[1]
                qtd_compra = int(compra[2])

                cur.execute(
                    "SELECT estoque, nome FROM produtos WHERE id = %s AND empresa_id = %s FOR UPDATE;",
                    (produto_id, empresa_id),
                )
                prod = cur.fetchone()
                if not prod or int(prod[0]) < qtd_compra:
                    flash(
                        "Nao e possivel estornar: o estoque atual do produto e menor que a quantidade comprada.",
                        "error",
                    )
                    conn.rollback()
                    return redirect(url_for("compras"))

                cur.execute(
                    "UPDATE produtos SET estoque = estoque - %s WHERE id = %s AND empresa_id = %s;",
                    (qtd_compra, produto_id, empresa_id),
                )
                cur.execute(
                    "UPDATE compras SET status = 'Cancelada' WHERE id = %s AND empresa_id = %s;",
                    (compra_id, empresa_id),
                )
                cur.execute(
                    """
                    UPDATE lancamentos_financeiros
                    SET status = 'Cancelado'
                    WHERE empresa_id = %s AND origem = 'compra' AND referencia_id = %s AND status != 'Cancelado';
                    """,
                    (empresa_id, compra_id),
                )

            conn.commit()
            flash(f"Compra #{compra_id} cancelada e estoque estornado (-{qtd_compra} un.).", "success")
        except Exception as exc:
            conn.rollback()
            flash(f"Erro ao cancelar compra: {exc}", "error")

    return redirect(url_for("compras"))


@app.route("/financeiro", methods=["GET", "POST"])
def financeiro():
    with get_db_connection() as conn:
        garantir_tabelas_compras_financeiro(conn)
        empresa = get_empresa_ativa(conn, session.get("empresa_id"))
        empresa_id = _empresa_id_seguro(empresa)
        if request.method == "POST" and not empresa_id:
            flash("Selecione ou cadastre uma empresa antes de acessar o Financeiro.", "warning")
            return redirect(url_for("empresas"))

        if request.method == "POST":
            acao = request.form.get("acao", "criar").strip()

            if acao == "baixar":
                lanc_id_raw = request.form.get("lancamento_id", "").strip()
                try:
                    lanc_id = int(lanc_id_raw)
                except ValueError:
                    lanc_id = None

                if lanc_id:
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            UPDATE lancamentos_financeiros
                            SET status = 'Pago', pago_em = COALESCE(pago_em, CURRENT_TIMESTAMP)
                            WHERE id = %s AND empresa_id = %s AND status = 'Pendente';
                            """,
                            (lanc_id, empresa_id),
                        )
                        afetados = cur.rowcount
                    conn.commit()
                    if afetados:
                        flash(f"Lancamento #{lanc_id} marcado como Pago.", "success")
                    else:
                        flash("Lancamento nao encontrado ou ja baixado/cancelado.", "warning")
                return redirect(url_for("financeiro"))

            tipo = request.form.get("tipo", "saida").strip()
            descricao = request.form.get("descricao", "").strip()
            forma_pagamento = request.form.get("forma_pagamento", "Dinheiro").strip() or "Dinheiro"
            status = request.form.get("status", "Pendente").strip()
            valor_raw = request.form.get("valor", "0").strip().replace(",", ".")
            vencimento_raw = request.form.get("vencimento", "").strip() or None

            if tipo not in ("entrada", "saida"):
                tipo = "saida"
            if status not in ("Pendente", "Pago"):
                status = "Pendente"

            try:
                valor = Decimal(valor_raw).quantize(Decimal("0.01"))
            except InvalidOperation:
                valor = None

            if not descricao or valor is None or valor <= Decimal("0.00"):
                flash("Informe descricao e valor maior que zero para o lancamento.", "error")
                return redirect(url_for("financeiro"))

            pago_em_sql = "CURRENT_TIMESTAMP" if status == "Pago" else "NULL"
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    INSERT INTO lancamentos_financeiros (
                        empresa_id, tipo, origem, descricao, forma_pagamento,
                        valor, status, vencimento, pago_em
                    )
                    VALUES (%s, %s, 'manual', %s, %s, %s, %s, %s, {pago_em_sql});
                    """,
                    (
                        empresa_id,
                        tipo,
                        descricao,
                        forma_pagamento,
                        valor,
                        status,
                        vencimento_raw,
                    ),
                )
            conn.commit()
            flash("Lancamento financeiro registrado com sucesso.", "success")
            return redirect(url_for("financeiro"))

        resumo = {
            "total_avista": Decimal("0.00"),
            "qtd_vendas": 0,
            "ticket_medio": Decimal("0.00"),
            "a_receber": Decimal("0.00"),
            "a_pagar": Decimal("0.00"),
            "saldo_caixa": Decimal("0.00"),
        }
        por_pagamento = []
        historico = []
        lancamentos = []

        if empresa_id:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        COALESCE(SUM(CASE WHEN tipo = 'entrada' AND status = 'Pago' THEN valor ELSE 0 END), 0)
                        - COALESCE(SUM(CASE WHEN tipo = 'saida' AND status = 'Pago' THEN valor ELSE 0 END), 0) AS saldo_caixa,
                        COALESCE(SUM(CASE WHEN tipo = 'entrada' AND status = 'Pendente' THEN valor ELSE 0 END), 0) AS a_receber,
                        COALESCE(SUM(CASE WHEN tipo = 'saida' AND status = 'Pendente' THEN valor ELSE 0 END), 0) AS a_pagar
                    FROM lancamentos_financeiros
                    WHERE empresa_id = %s AND status != 'Cancelado';
                    """,
                    (empresa_id,),
                )
                fin_row = cur.fetchone()
                if fin_row:
                    resumo["saldo_caixa"] = Decimal(str(fin_row[0] or 0))
                    resumo["a_receber"] = Decimal(str(fin_row[1] or 0))
                    resumo["a_pagar"] = Decimal(str(fin_row[2] or 0))

                cur.execute(
                    """
                    SELECT
                        id, criado_em, tipo, origem, descricao,
                        forma_pagamento, valor, status, vencimento
                    FROM lancamentos_financeiros
                    WHERE empresa_id = %s
                    ORDER BY id DESC;
                    """,
                    (empresa_id,),
                )
                lancamentos = cur.fetchall()

                cur.execute("SELECT to_regclass('public.vendas');")
                tem_vendas = cur.fetchone()[0] is not None
                if tem_vendas:
                    cur.execute(
                        """
                        SELECT column_name
                        FROM information_schema.columns
                        WHERE table_schema = 'public' AND table_name = 'vendas';
                        """
                    )
                    cols_vendas = {r[0] for r in cur.fetchall()}
                    if "empresa_id" in cols_vendas:
                        valor_col = "total" if "total" in cols_vendas else ("valor_total" if "valor_total" in cols_vendas else None)
                        pag_col = "forma_pagamento" if "forma_pagamento" in cols_vendas else None
                        data_col = "criado_em" if "criado_em" in cols_vendas else ("data" if "data" in cols_vendas else None)

                        if valor_col:
                            cur.execute(
                                f"""
                                SELECT COUNT(*), COALESCE(SUM({valor_col}), 0)
                                FROM vendas
                                WHERE empresa_id = %s;
                                """,
                                (empresa_id,),
                            )
                            v_res = cur.fetchone()
                            qtd = int(v_res[0] or 0)
                            tot = Decimal(str(v_res[1] or 0))
                            resumo["qtd_vendas"] = qtd
                            resumo["total_avista"] = tot
                            resumo["ticket_medio"] = (tot / Decimal(qtd)).quantize(Decimal("0.01")) if qtd > 0 else Decimal("0.00")

                            if pag_col:
                                cur.execute(
                                    f"""
                                    SELECT COALESCE({pag_col}, 'Nao informado'), COUNT(*), COALESCE(SUM({valor_col}), 0)
                                    FROM vendas
                                    WHERE empresa_id = %s
                                    GROUP BY COALESCE({pag_col}, 'Nao informado')
                                    ORDER BY 3 DESC;
                                    """,
                                    (empresa_id,),
                                )
                                por_pagamento = cur.fetchall()

                            order_expr = f"{data_col} DESC NULLS LAST, id DESC" if data_col else "id DESC"
                            dt_expr = data_col if data_col else "NULL"
                            pg_expr = pag_col if pag_col else "'Nao informado'"
                            cur.execute(
                                f"""
                                SELECT id, {dt_expr}, 'Consumidor final', '-', {pg_expr}, {valor_col}
                                FROM vendas
                                WHERE empresa_id = %s
                                ORDER BY {order_expr}
                                LIMIT 50;
                                """,
                                (empresa_id,),
                            )
                            historico = cur.fetchall()

    return render_template(
        "financeiro.html",
        active_page="financeiro",
        resumo=resumo,
        por_pagamento=por_pagamento,
        historico=historico,
        lancamentos=lancamentos,
    )


@app.context_processor
def injetar_notificacoes_estoque():
    itens_baixo = []
    try:
        with get_db_connection() as conn:
            empresa = get_empresa_ativa(conn, session.get("empresa_id"))
            empresa_id = _empresa_id_seguro(empresa)
            if empresa_id:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT id, nome, COALESCE(estoque, 0)
                        FROM produtos
                        WHERE empresa_id = %s
                          AND COALESCE(estoque, 0) < 5
                        ORDER BY COALESCE(estoque, 0) ASC, nome ASC
                        LIMIT 30;
                        """,
                        (empresa_id,),
                    )
                    for pid, nome, est in cur.fetchall():
                        itens_baixo.append({
                            "id": pid,
                            "nome": nome,
                            "estoque": int(est or 0),
                        })
    except Exception:
        itens_baixo = []
    return {
        "notificacoes_estoque_baixo": itens_baixo,
        "qtd_estoque_baixo": len(itens_baixo),
    }


@app.route("/configuracoes", methods=["GET", "POST"])
def configuracoes():
    empresa = None
    try:
        with get_db_connection() as conn:
            garantir_tabelas_base(conn)
            empresa = get_empresa_ativa(conn, session.get("empresa_id"))
    except Exception as exc:
        flash(f"Não foi possível carregar os dados da empresa: {exc}", "warning")

    if request.method == "POST":
        alerta_raw = (request.form.get("alerta_estoque_min") or "5").strip()
        try:
            alerta_num = int(alerta_raw)
            if alerta_num < 1 or alerta_num > 1000:
                raise ValueError()
            session["alerta_estoque_min"] = alerta_num
            flash(f"Preferência salva: limite de referência em {alerta_num} unidade(s).", "success")
        except ValueError:
            flash("Informe um número entre 1 e 1000.", "warning")
        return redirect(url_for("configuracoes"))

    return render_template(
        "configuracoes.html",
        pagina="configuracoes",
        empresa_ativa=_formatar_empresa_ctx(empresa),
        alerta_estoque_min=session.get("alerta_estoque_min", 5),
    )


@app.route("/ajuda")
def ajuda():
    empresa = None
    try:
        with get_db_connection() as conn:
            garantir_tabelas_base(conn)
            empresa = get_empresa_ativa(conn, session.get("empresa_id"))
    except Exception as exc:
        flash(f"Não foi possível carregar os dados da empresa: {exc}", "warning")

    return render_template(
        "ajuda.html",
        pagina="ajuda",
        empresa_ativa=_formatar_empresa_ctx(empresa),
    )


@app.route("/empresas/trocar/<int:empresa_id>", methods=["POST"])
def trocar_empresa_ativa(empresa_id):
    if not session.get("usuario_id"):
        flash("Faça login para alternar entre suas empresas.", "warning")
        return redirect(url_for("auth.login"))

    permitidas = _ids_empresas_da_conta()
    if int(empresa_id) not in permitidas:
        flash("Empresa não vinculada à sua conta.", "warning")
        return redirect(url_for("empresas"))

    with get_db_connection() as conn:
        emp = get_empresa_ativa(conn, int(empresa_id))
        if not emp:
            flash("Empresa não encontrada.", "warning")
            return redirect(url_for("empresas"))
        _marcar_empresa_autenticada(emp[0])
        session["empresa_id"] = int(emp[0])
        session["empresa_nome"] = emp[1]
        flash("Empresa ativa alternada para '{}'.".format(emp[1]), "success")

    destino = (request.form.get("next") or request.referrer or "").strip()
    if destino and "/empresas/trocar/" not in destino:
        return redirect(destino)
    return redirect(url_for("dashboard"))


if __name__ == "__main__":
    host = os.getenv("FLASK_HOST", "0.0.0.0")
    port = int(os.getenv("FLASK_PORT", "5000"))
    debug = os.getenv("FLASK_DEBUG", "False").lower() == "true"
    app.run(host=host, port=port, debug=debug)
