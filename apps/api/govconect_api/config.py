"""
Configuração da API, lida SOMENTE do ambiente.

Nada de `st.secrets` aqui: a API não conhece o Streamlit, e um segredo
que dependesse de `.streamlit/secrets.toml` faria a API herdar o
arquivo do app antigo sem ninguém decidir.

A regra que atravessa o arquivo: configuração ruim em staging ou
produção NÃO sobe. Um servidor que "funciona com aviso" depois de ler
`GOVDOCS_MODO_ABERTO=1` é um servidor aberto que avisa — e aviso em log
ninguém lê às três da manhã.
"""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from src.precos import verificacao

AMBIENTES = ("development", "test", "staging", "production")
AMBIENTES_PROTEGIDOS = ("staging", "production")

_VERDADEIRO = ("1", "true", "on", "sim", "yes")
# Itens do lote em paralelo: o padrão é o valor medido; o máximo protege o
# VPS de 1 vCPU e as fontes públicas de um valor digitado errado.
COLETA_PARALELO_PADRAO = 4
COLETA_PARALELO_MAXIMO = 8


class ConfiguracaoInvalida(RuntimeError):
    """A API se recusa a subir. A mensagem nunca carrega valor de segredo."""


@dataclass(frozen=True)
class Configuracao:
    ambiente: str
    supabase_url: str
    origens_cors: tuple[str, ...]
    # Chave PUBLICÁVEL: vai no cabeçalho `apikey` das chamadas ao
    # PostgREST, ao lado do JWT do usuário. Nunca a chave de servidor —
    # esta API não a lê, e por isso não pode atravessar o RLS.
    supabase_chave_publica: str = field(default="", repr=False)
    # Só para a pilha descartável local, que assina com segredo HS256.
    # Produção assina com ES256 e publica o JWKS; lá o segredo é recusado.
    jwt_segredo_hs256: str = field(default="", repr=False)
    limite_por_minuto: int = 120
    # Pesquisa de preços na API (P04). DESLIGADA por padrão em todo
    # ambiente: 05_SEGURANCA manda não ligar `price_research` antes de
    # auth + RLS + limites + auditoria aprovados. Ligar é ato explícito.
    precos_habilitado: bool = False
    # Fila das tarefas longas (P04c). Vazia = sem fila: a coleta responde
    # 503 em vez de rodar dentro da requisição.
    redis_url: str = field(default="", repr=False)
    # `nenhuma` só existe para a pilha de teste: a coleta roda o fluxo
    # inteiro sem sair para PNCP/Compras.gov. Recusada em produção.
    fontes_coleta: str = "padrao"
    # ADR-010: a ÚNICA credencial de servidor da API, e só para a Admin API
    # do Auth (gestão de usuários). Vazia = gestão de usuários indisponível
    # (503), resto da API igual. Nunca vai ao PostgREST nem ao domínio.
    auth_admin_chave: str = field(default="", repr=False)
    # Escrita do Centro de Governança NA INTERFACE NOVA (M8b). DESLIGADA por
    # padrão: a flag `governance_center` é a mesma que liga o Centro do
    # Streamlit e está ligada em produção; esta trava é do AMBIENTE (não do
    # painel), para a interface nova poder ler sem passar a escrever.
    governanca_escrita: bool = False
    # GovBot na interface nova (M4). DESLIGADO por padrão: cada pergunta
    # pode chamar o motor de IA (custo) e a Base de Conhecimento. Ligar é
    # ato explícito do operador, no AMBIENTE — nunca pelo painel.
    govbot_habilitado: bool = False
    # WordCraft Workspace na interface nova (Issue #137). Trava do AMBIENTE,
    # desligada por padrão: ligada, a rota ainda exige o tenant no canário
    # `wordcraft_editor` (tenant_modulos). Desligar aqui é o corte global.
    wordcraft_workspace: bool = False
    # Canário por conta: com a lista preenchida, só estes `auth_user_id` veem o
    # editor. O canário de tenant não basta quando a prefeitura é uma só e a
    # flag é global. Vazia = todas as contas que passam pelas outras travas.
    wordcraft_contas: frozenset[str] = frozenset()
    # ADR-011: credencial que só chama as RPCs
    # de commit documental nativo, que o banco concede apenas a service_role.
    # Vazia = o editor abre e lê, e salvar/aprovar respondem 503 sem tocar o
    # banco. Nunca vai ao domínio fora de `escrita_documental`.
    documentos_escrita_chave: str = field(default="", repr=False)
    # Itens do lote de cotação processados AO MESMO TEMPO no worker
    # (28/11/2026). Cada item é quase só espera de rede; o teto por fonte
    # protege as fontes públicas (Compras.gov, PNCP). Medido antes de subir:
    # docs/pesquisa-precos-2026-11/E_ESTABILIDADE_E_PARALELO.md.
    coleta_paralelo: int = 4
    # ADR-012: chave da Admin API do Auth usada SÓ para abrir a sessão
    # própria do lote. Em produção é a mesma `auth_admin_chave`.
    sessao_lote_chave: str = field(default="", repr=False)
    # ADR-013: credencial que só registra e consulta a emissão de relatórios
    # (três RPCs e um bucket privado). Vazia = com a flag ligada, a emissão é
    # recusada e a consulta pública responde 503 — nunca "inexistente".
    verificacao_chave: str = field(default="", repr=False)
    # O endereço impresso no QR. Errado, todo relatório emitido aponta para o
    # lugar errado para sempre: por isso é conferido na subida.
    url_publica: str = verificacao.URL_PADRAO

    @property
    def jwt_emissor(self) -> str:
        return f"{self.supabase_url}/auth/v1" if self.supabase_url else ""

    @property
    def jwks_url(self) -> str:
        return f"{self.jwt_emissor}/.well-known/jwks.json" if self.jwt_emissor else ""

    @property
    def autenticacao_configurada(self) -> bool:
        return bool(self.supabase_url and self.supabase_chave_publica)

    @property
    def protegido(self) -> bool:
        return self.ambiente in AMBIENTES_PROTEGIDOS

    @property
    def expor_documentacao(self) -> bool:
        # /docs e /redoc só em desenvolvimento: a especificação versionada
        # mora em `openapi.v1.json`, e a página interativa em produção é
        # um mapa entregue a quem varre o domínio.
        return self.ambiente in ("development", "test")


def _ler(ambiente: dict[str, str], nome: str) -> str:
    return (ambiente.get(nome) or "").strip()


def _papel_de_chave_jwt(valor: str) -> str:
    """Papel DECLARADO numa chave legada em formato JWT; "" se não for JWT.

    Sem verificar assinatura: aqui só interessa recusar a `service_role`
    colada no lugar da `anon`, e o papel declarado basta para isso.
    """
    import base64
    import json

    partes = valor.split(".")
    if len(partes) != 3:
        return ""
    try:
        carga = partes[1] + "=" * (-len(partes[1]) % 4)
        return str(json.loads(base64.urlsafe_b64decode(carga)).get("role", ""))
    except Exception:  # noqa: BLE001 — chave opaca não é JWT
        return ""


def _origem_valida(origem: str, protegido: bool) -> bool:
    partes = urlsplit(origem)
    if partes.path not in ("", "/") or partes.query or partes.fragment:
        return False
    if partes.scheme == "https" and partes.hostname:
        return True
    # http só para a máquina do desenvolvedor, e só fora de staging/produção
    return (not protegido and partes.scheme == "http"
            and partes.hostname in ("localhost", "127.0.0.1"))


def carregar(ambiente: dict[str, str] | None = None) -> Configuracao:
    """Lê e valida. Levanta `ConfiguracaoInvalida` em vez de adivinhar."""
    env = dict(os.environ if ambiente is None else ambiente)

    nome_ambiente = _ler(env, "APP_ENV") or "development"
    if nome_ambiente not in AMBIENTES:
        raise ConfiguracaoInvalida(
            f"APP_ENV desconhecido; use um de {', '.join(AMBIENTES)}.")
    protegido = nome_ambiente in AMBIENTES_PROTEGIDOS

    # A API não tem modo aberto, em ambiente nenhum. A variável existe
    # para o Streamlit de desenvolvimento; ligada num deploy da API ela
    # só pode ser engano ou cópia do env antigo — e as duas coisas
    # merecem parar a subida, não ser ignoradas em silêncio.
    if protegido and _ler(env, "GOVDOCS_MODO_ABERTO").lower() in _VERDADEIRO:
        raise ConfiguracaoInvalida(
            "GOVDOCS_MODO_ABERTO ligado em ambiente protegido. A API não "
            "tem modo aberto; remova a variável.")

    supabase_url = _ler(env, "SUPABASE_URL").rstrip("/")
    if supabase_url:
        partes = urlsplit(supabase_url)
        if not partes.hostname or (protegido and partes.scheme != "https"):
            raise ConfiguracaoInvalida(
                "SUPABASE_URL inválida (staging e produção exigem https).")
    elif protegido:
        raise ConfiguracaoInvalida("SUPABASE_URL ausente.")

    origens = tuple(o.strip().rstrip("/") for o in
                    _ler(env, "GOVCONECT_CORS_ORIGINS").split(",") if o.strip())
    # Curinga com credencial é o CORS que libera o cookie da sessão para
    # qualquer site. Recusado em TODO ambiente: o hábito de desenvolvimento
    # é exatamente o que vai parar em produção.
    if "*" in origens:
        raise ConfiguracaoInvalida(
            "GOVCONECT_CORS_ORIGINS não aceita '*'; liste as origens.")
    invalidas = [o for o in origens if not _origem_valida(o, protegido)]
    if invalidas:
        raise ConfiguracaoInvalida(
            f"Origem CORS inválida: {invalidas[0]} (só esquema://host[:porta]; "
            "https em staging e produção).")

    chave_publica = _ler(env, "SUPABASE_KEY")
    if protegido and not chave_publica:
        raise ConfiguracaoInvalida("SUPABASE_KEY (chave publicável) ausente.")
    # A chave de servidor no lugar da publicável é o erro que faria a API
    # atravessar o RLS sem ninguém notar. Recusa pelo formato conhecido.
    if (chave_publica.startswith("sb_secret_")
            or _papel_de_chave_jwt(chave_publica) == "service_role"):
        raise ConfiguracaoInvalida(
            "SUPABASE_KEY recebeu a chave de servidor; use a publicável.")

    segredo = _ler(env, "SUPABASE_JWT_SECRET")
    if segredo and nome_ambiente == "production":
        raise ConfiguracaoInvalida(
            "SUPABASE_JWT_SECRET não é aceito em produção: a verificação é "
            "pelo JWKS (ES256). Remova a variável.")

    try:
        limite = int(_ler(env, "GOVCONECT_LIMITE_POR_MINUTO") or 120)
    except ValueError:
        raise ConfiguracaoInvalida(
            "GOVCONECT_LIMITE_POR_MINUTO precisa ser inteiro.") from None
    if not 1 <= limite <= 10_000:
        raise ConfiguracaoInvalida("GOVCONECT_LIMITE_POR_MINUTO fora de 1–10000.")

    redis_url = _ler(env, "REDIS_URL")
    if redis_url and urlsplit(redis_url).scheme not in ("redis", "rediss"):
        raise ConfiguracaoInvalida("REDIS_URL precisa ser redis:// ou rediss://.")
    # O aviso da fila leva o token do usuário (ADR-004): Redis sem senha
    # em staging/produção é token legível para quem alcançar a rede. A
    # mensagem não repete a URL (que, com senha, seria o segredo).
    if redis_url and protegido and not urlsplit(redis_url).password:
        raise ConfiguracaoInvalida(
            "REDIS_URL sem senha em ambiente protegido. Use "
            "redis://:<senha>@redis:6379/0 (RUNBOOK_P06.md).")
    fontes = _ler(env, "GOVCONECT_FONTES_COLETA") or "padrao"
    # `indice`: só o índice do PNCP (0042), sem rede externa — o caminho do
    # piloto na pilha de teste (E2E com propostas de verdade).
    if fontes not in ("padrao", "nenhuma", "indice"):
        raise ConfiguracaoInvalida("GOVCONECT_FONTES_COLETA: use padrao, nenhuma ou indice.")
    if fontes != "padrao" and nome_ambiente == "production":
        raise ConfiguracaoInvalida(
            f"GOVCONECT_FONTES_COLETA={fontes} é só para teste; recusado em produção.")

    admin = _ler(env, "GOVCONECT_AUTH_ADMIN_KEY")
    if admin and _papel_de_chave_jwt(admin) == "service_role":
        raise ConfiguracaoInvalida(
            "GOVCONECT_AUTH_ADMIN_KEY: use a chave secreta nova (sb_secret_...), "
            "não o JWT legado service_role.")
    if admin and not admin.startswith("sb_secret_"):
        raise ConfiguracaoInvalida("GOVCONECT_AUTH_ADMIN_KEY precisa ser uma chave sb_secret_.")

    # ADR-012: a sessão própria do lote usa a MESMA chave da Admin API do
    # Auth. Só a pilha descartável do CI (APP_ENV=test E pedido explícito)
    # pode dar outra — o JWT legado dela —, sem ligar a gestão de usuários
    # do E2E, que prova a tela SEM a chave.
    sessao_lote = admin
    pilha = _ler(env, "GOVCONECT_PILHA_SESSAO_LOTE_KEY")
    if pilha:
        if not (nome_ambiente == "test" and _ler(env, "GOVCONECT_PILHA_DESCARTAVEL") == "1"):
            raise ConfiguracaoInvalida(
                "GOVCONECT_PILHA_SESSAO_LOTE_KEY só existe na pilha descartável do CI.")
        sessao_lote = pilha

    documental = _ler(env, "GOVCONECT_DOCUMENTOS_ESCRITA_KEY")
    if documental and documental == admin:
        # Uma chave, um uso (ADR-010): a da Admin API do Auth não serve aqui.
        raise ConfiguracaoInvalida(
            "GOVCONECT_DOCUMENTOS_ESCRITA_KEY não pode repetir GOVCONECT_AUTH_ADMIN_KEY.")
    if (documental and not documental.startswith("sb_secret_")
            and not (nome_ambiente == "test" and _papel_de_chave_jwt(documental) == "service_role")):
        # O JWT legado service_role só existe na pilha descartável do CI, com
        # APP_ENV=test explícito: ambiente ausente vira development, e não vale.
        raise ConfiguracaoInvalida(
            "GOVCONECT_DOCUMENTOS_ESCRITA_KEY precisa ser uma chave sb_secret_.")

    # ADR-013. Uma chave, um uso, como as outras duas.
    da_verificacao = _ler(env, "GOVCONECT_VERIFICACAO_KEY")
    if da_verificacao and not (nome_ambiente == "test"
                               and _papel_de_chave_jwt(da_verificacao) == "service_role"):
        if not da_verificacao.startswith("sb_secret_"):
            raise ConfiguracaoInvalida("GOVCONECT_VERIFICACAO_KEY precisa ser uma chave sb_secret_.")
        if da_verificacao in (admin, documental):
            raise ConfiguracaoInvalida(
                "GOVCONECT_VERIFICACAO_KEY não pode repetir outra credencial de servidor.")
    try:
        url_publica = verificacao.url_publica(env)
    except ValueError as exc:
        raise ConfiguracaoInvalida(str(exc)) from None
    if protegido and not url_publica.startswith("https://"):
        raise ConfiguracaoInvalida("GOVCONECT_URL_PUBLICA exige https em staging e produção.")

    try:
        paralelo = int(_ler(env, "GOVCONECT_COLETA_PARALELO") or COLETA_PARALELO_PADRAO)
    except ValueError:
        raise ConfiguracaoInvalida("GOVCONECT_COLETA_PARALELO precisa ser inteiro.") from None
    if not 1 <= paralelo <= COLETA_PARALELO_MAXIMO:
        raise ConfiguracaoInvalida(
            f"GOVCONECT_COLETA_PARALELO fora de 1–{COLETA_PARALELO_MAXIMO}.")

    contas = [c.strip().lower() for c in _ler(env, "GOVCONECT_WORDCRAFT_WORKSPACE_CONTAS").split(",") if c.strip()]
    for conta in contas:
        try:
            uuid.UUID(conta)
        except ValueError:
            # Id digitado errado abriria um canário sem ninguém dentro, em silêncio.
            raise ConfiguracaoInvalida(
                "GOVCONECT_WORDCRAFT_WORKSPACE_CONTAS: use auth_user_id (UUID) separados por vírgula.") from None

    return Configuracao(ambiente=nome_ambiente, supabase_url=supabase_url,
                        origens_cors=origens,
                        supabase_chave_publica=chave_publica,
                        jwt_segredo_hs256=segredo, limite_por_minuto=limite,
                        precos_habilitado=_ler(env, "PRICE_RESEARCH_ENABLED").lower()
                        in _VERDADEIRO,
                        redis_url=redis_url, fontes_coleta=fontes, auth_admin_chave=admin,
                        governanca_escrita=_ler(env, "GOVCONECT_GOVERNANCA_ESCRITA").lower()
                        in _VERDADEIRO,
                        govbot_habilitado=_ler(env, "GOVCONECT_GOVBOT").lower() in _VERDADEIRO,
                        wordcraft_workspace=_ler(env, "GOVCONECT_WORDCRAFT_WORKSPACE").lower()
                        in _VERDADEIRO,
                        wordcraft_contas=frozenset(contas),
                        documentos_escrita_chave=documental, coleta_paralelo=paralelo,
                        sessao_lote_chave=sessao_lote,
                        verificacao_chave=da_verificacao, url_publica=url_publica)
