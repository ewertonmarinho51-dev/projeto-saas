"""
Fábrica da API do Gov Conect.

`criar_app()` não lê nada no import: quem sobe o servidor é `asgi.py`,
e os testes montam a aplicação com o ambiente que quiserem. Assim um
`import govconect_api.main` nunca derruba a coleta de testes por causa
de uma variável da máquina.

Esta API convive com o Streamlit (estratégia strangler, ADR-006). De
`src/` importa só módulo puro (hoje `src.processos`) — a prova mecânica
está em `tests/test_sem_streamlit.py`.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel

from . import (analise_documental, artefatos, base_conhecimento, cadastro_institucional, cesta, coleta, cotacao_externa, demandas,
               documentos_nativos, elaboracao, erros, formulario, govbot, governanca_central, instituicao,
               precos, precos_escrita, precos_estatisticas, precos_gestao, precos_referencias, precos_cmed, precos_sicro, precos_sigtap,
               processos, relatorios,
               usuarios_admin, verificacao_relatorios)
from .admin_auth import AdminDoAuth
from .observabilidade import METRICAS
from .camadas import CamadaDeRequisicao, TetoDoCorpo
from .config import Configuracao, carregar
from .limites import Limitador, aplicar_limite
from .seguranca import Identidade, VerificadorDeToken, exigir_identidade
from .supabase_rest import ClienteRest
from .verificador import VerificadorSupabase
from src.precos import verificacao
from src.streamlit_opcional import configurar_supabase

VERSAO_API = "0.3.0"


class Vivo(BaseModel):
    status: str


class Pronto(BaseModel):
    status: str
    checks: dict[str, str]


class Me(BaseModel):
    auth_user_id: str
    tenant_id: str
    papel: str
    secretaria_id: str | None = None
    # Centro de Governança disponível para quem chama (flag + papel): o menu
    # da interface nova só mostra o item quando é verdade.
    governanca: bool = False


def _rotas_de_saude(config: Configuracao) -> APIRouter:
    rotas = APIRouter(prefix="/health", tags=["saude"])

    @rotas.get("/live", response_model=Vivo)
    def vivo() -> Vivo:
        # Sem tocar Supabase, Redis ou provedor de IA. Se o liveness
        # dependesse deles, uma queda do provedor faria o orquestrador
        # reiniciar a API em cascata — e reiniciar não conserta o
        # provedor de ninguém.
        return Vivo(status="ok")

    @rotas.get("/ready", response_model=Pronto,
               responses={503: {"model": Pronto}})
    def pronto(request: Request) -> JSONResponse:
        # Só nomes e "ok"/"ausente": nem URL, nem prefixo de chave, nem
        # mensagem de erro do provedor. Prontidão é lida por máquina, e
        # o que ela expõe fica exposto para quem alcançar a rota.
        checks = {
            "configuracao": "ok" if config.supabase_url else "ausente",
            "verificador_de_token": (
                "ok" if request.app.state.verificador_de_token is not None
                else "ausente"),
        }
        ok = all(v == "ok" for v in checks.values())
        corpo = Pronto(status="ready" if ok else "not_ready", checks=checks)
        return JSONResponse(corpo.model_dump(), status_code=200 if ok else 503)

    @rotas.get("/metrics", response_class=PlainTextResponse)
    def metricas() -> PlainTextResponse:
        # RED por rota, no formato do Prometheus. Só a rede interna alcança
        # a API; o Caddy do corte não tem rota para ela. Rótulos são modelo
        # de rota, método e classe de status: nada de usuário ou município.
        return PlainTextResponse(METRICAS.texto(), media_type="text/plain; version=0.0.4")

    return rotas


def _rotas_v1() -> APIRouter:
    # A dependência está no ROTEADOR, não em cada rota: rota nova nasce
    # protegida, e esquecer a guarda passa a exigir esforço.
    # Ordem importa: o limite conta por USUÁRIO verificado, então vem
    # depois da identidade.
    rotas = APIRouter(prefix="/api/v1", tags=["v1"],
                      dependencies=[Depends(exigir_identidade),
                                    Depends(aplicar_limite)])

    @rotas.get("/me", response_model=Me,
               responses={401: {"description": "Sessão ausente ou inválida"},
                          503: {"description": "Autenticação indisponível"}})
    def me(identidade: Identidade = Depends(exigir_identidade)) -> Me:
        try:
            governanca = governanca_central.centro_disponivel(identidade)
        except Exception:  # noqa: BLE001 — o menu não derruba o /me
            governanca = False
        return Me(auth_user_id=identidade.auth_user_id,
                  tenant_id=identidade.tenant_id, papel=identidade.papel,
                  secretaria_id=identidade.secretaria_id, governanca=governanca)

    # Formulário antes de processos: tem rota estática sob /processos.
    rotas.include_router(formulario.rotas())
    rotas.include_router(demandas.rotas())
    rotas.include_router(instituicao.rotas())
    rotas.include_router(cadastro_institucional.rotas())
    rotas.include_router(base_conhecimento.rotas())
    rotas.include_router(usuarios_admin.rotas())
    rotas.include_router(governanca_central.rotas())
    rotas.include_router(processos.rotas())
    rotas.include_router(precos.rotas())
    rotas.include_router(cesta.rotas())
    rotas.include_router(precos_escrita.rotas())
    rotas.include_router(precos_gestao.rotas())
    rotas.include_router(cotacao_externa.rotas())
    rotas.include_router(precos_estatisticas.rotas())
    rotas.include_router(precos_referencias.rotas())
    rotas.include_router(precos_referencias.rotas_seop())
    rotas.include_router(precos_sigtap.rotas())
    rotas.include_router(precos_sicro.rotas())
    rotas.include_router(precos_cmed.rotas())
    rotas.include_router(coleta.rotas())
    rotas.include_router(relatorios.rotas())
    rotas.include_router(verificacao_relatorios.rotas())
    rotas.include_router(govbot.rotas())
    rotas.include_router(documentos_nativos.rotas())
    rotas.include_router(elaboracao.rotas())
    rotas.include_router(analise_documental.rotas())
    return rotas


def _montar_autenticacao(config: Configuracao, rest: ClienteRest | None):
    """(verificador, rest) a partir da configuração; (None, None) sem ela."""
    if not config.autenticacao_configurada:
        return None, rest
    rest = rest or ClienteRest(config.supabase_url, config.supabase_chave_publica)
    if config.jwt_segredo_hs256:
        verificador = VerificadorSupabase(emissor=config.jwt_emissor, rest=rest,
                                          segredo_hs256=config.jwt_segredo_hs256)
    else:
        verificador = VerificadorSupabase(emissor=config.jwt_emissor, rest=rest,
                                          jwks_url=config.jwks_url)
    return verificador, rest


def criar_app(config: Configuracao | None = None,
              verificador: VerificadorDeToken | None = None,
              rest: ClienteRest | None = None,
              fila: "coleta.Fila | None" = None,
              deposito: "artefatos.Deposito | None" = None,
              admin_auth: "AdminDoAuth | None" = None,
              servidor_de_verificacao: "verificacao.ServidorDeVerificacao | None" = None
              ) -> FastAPI:
    config = config or carregar()
    if config.autenticacao_configurada:
        # O domínio (`db.cliente_do_usuario`) usa a MESMA URL e chave
        # publicável da API — nunca uma segunda fonte de configuração.
        configurar_supabase(config.supabase_url, config.supabase_chave_publica)
    if verificador is None:
        verificador, rest = _montar_autenticacao(config, rest)
    app = FastAPI(
        title="Gov Conect API",
        version=VERSAO_API,
        docs_url="/docs" if config.expor_documentacao else None,
        redoc_url=None,
        openapi_url="/openapi.json" if config.expor_documentacao else None,
    )
    app.state.config = config
    app.state.verificador_de_token = verificador
    app.state.rest = rest
    if fila is None and config.redis_url:
        # Só com Redis configurado: o Celery é pesado. O app de envio usa a
        # URL desta configuração — não a do ambiente lido no import.
        from .fila import FilaCelery, _criar_celery

        fila = FilaCelery(_criar_celery(config.redis_url))
    app.state.fila = fila
    if deposito is None and config.redis_url:
        # O arquivo gerado espera o download no mesmo Redis da fila.
        deposito = artefatos.DepositoRedis(config.redis_url)
    app.state.deposito = deposito
    # Cofre da sessão própria do lote (ADR-012), no Redis da fila.
    app.state.cofre_lote = None
    if config.redis_url:
        from .sessao_lote import CofreRedis

        app.state.cofre_lote = CofreRedis(config.redis_url)
    app.state.limitador = Limitador(config.limite_por_minuto)
    # Cotação externa: total da porta pública e por convite.
    app.state.limitador_externo = (Limitador(300), Limitador(20))
    if admin_auth is None and config.auth_admin_chave and config.supabase_url:
        # ADR-010: a chave de servidor só existe dentro deste cliente.
        admin_auth = AdminDoAuth(config.supabase_url, config.auth_admin_chave)
    app.state.admin_auth = admin_auth
    # ADR-012: quem abre a sessão própria do lote. Em produção, o MESMO
    # cliente da Admin API; na pilha do CI, um cliente com a chave dela.
    app.state.admin_sessao_lote = admin_auth
    if config.sessao_lote_chave and config.sessao_lote_chave != config.auth_admin_chave             and config.supabase_url:
        app.state.admin_sessao_lote = AdminDoAuth(
            config.supabase_url, config.sessao_lote_chave,
            legado_de_teste=config.ambiente == "test")
    if (servidor_de_verificacao is None and config.verificacao_chave
            and config.supabase_url):
        # ADR-013: a credencial só existe dentro deste cliente.
        servidor_de_verificacao = verificacao.ServidorDeVerificacao(
            config.supabase_url, config.verificacao_chave)
    app.state.servidor_de_verificacao = servidor_de_verificacao
    app.state.limitador_publico = Limitador(verificacao_relatorios.POR_CLIENTE)
    app.state.limitador_publico_total = Limitador(verificacao_relatorios.TOTAL)
    # WordCraft Workspace: pontes dos editores abertos (1 worker) e o motor,
    # carregado na primeira abertura (testes injetam o seu).
    app.state.sessoes_documentais = documentos_nativos.Sessoes()
    app.state.motor_documental = None

    erros.instalar(app)

    app.include_router(_rotas_de_saude(config))
    app.include_router(_rotas_v1())
    app.include_router(verificacao_relatorios.rotas_publicas())
    # A única porta sem conta (0068): fora do roteador protegido, por nome.
    app.include_router(cotacao_externa.rotas_do_fornecedor())

    app.add_middleware(TetoDoCorpo)
    if config.origens_cors:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(config.origens_cors),
            allow_credentials=True,
            allow_methods=["GET", "POST", "PATCH", "DELETE"],
            allow_headers=["Authorization", "Content-Type", "Idempotency-Key",
                           "If-Match", "X-Request-ID"],
            expose_headers=["X-Request-ID", "ETag", "Location", "Retry-After",
                            "Idempotent-Replayed"],
            max_age=600,
        )
    # Por último = mais externa: até a resposta do CORS leva request_id.
    app.add_middleware(CamadaDeRequisicao)
    return app
