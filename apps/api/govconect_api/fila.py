"""
Fila das tarefas longas: Celery sobre Redis (ADR-004).

    celery -A govconect_api.fila:celery worker --concurrency=1 --loglevel=INFO

* `acks_late` + `reject_on_worker_lost`: worker que morre no meio devolve
  o aviso à fila; o próximo retoma do estado dos itens no banco.
* `prefetch=1`, concorrência 1 no VPS (ADR-007): medir antes de subir.
* Retry só para erro transitório (banco/rede), com backoff e jitter, no
  máximo 3; depois disso o job fica `failed` com código — é a "fila de
  mortos" lógica, consultável e reprocessável com um novo pedido.
* O token do usuário nunca aparece em log nem em painel (`argsrepr`), e o
  aviso expira junto com ele (`expires`): aviso velho não acorda worker
  com credencial vencida.
"""

from __future__ import annotations

import logging
import random
import time
from dataclasses import replace

from celery import Celery
from celery.signals import worker_init, worker_ready

from .coleta import (ErroTransitorio, atualizar_job, expiracao_do_token,
                     processar_job, _agora_iso)
from .config import carregar
from .erros import ErroApi
from .supabase_rest import ClienteRest

_log = logging.getLogger("govconect_api")

NOME_TAREFA = "govconect.coletar_precos"
NOME_TAREFA_RELATORIO = "govconect.emitir_relatorio"
NOME_TAREFA_ELABORACAO = "govconect.elaborar_documento"
TAREFAS = {"coleta": NOME_TAREFA, "relatorio": NOME_TAREFA_RELATORIO,
           "elaboracao": NOME_TAREFA_ELABORACAO}
MAX_TENTATIVAS = 3


def _criar_celery(redis_url: str) -> Celery:
    app = Celery("govconect", broker=redis_url or "redis://indisponivel.invalid:6379/0")
    app.conf.update(
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=1,
        task_time_limit=3600,
        task_soft_time_limit=3540,
        task_serializer="json",
        accept_content=["json"],
        task_ignore_result=True,          # o resultado é o job no banco
        broker_connection_retry_on_startup=True,
        broker_transport_options={"visibility_timeout": 3700},
        worker_hijack_root_logger=False,
    )
    return app


# ADR-010/011: o worker não guarda as chaves só da API nem na configuração.
_config = replace(carregar(), auth_admin_chave="", documentos_escrita_chave="",
                  verificacao_chave="")
celery = _criar_celery(_config.redis_url)


# ADR-010, 011 e 013: as chaves da Admin API do Auth, do commit documental e
# do registro de relatórios
# chegam ao worker porque o compose dá o mesmo `api.env` aos dois. O worker
# não as usa, e roda o LibreOffice (que herdaria o ambiente) sobre texto de
# usuário e de fontes externas.
CREDENCIAIS_SO_DA_API = ("GOVCONECT_AUTH_ADMIN_KEY", "GOVCONECT_DOCUMENTOS_ESCRITA_KEY",
                         "GOVCONECT_VERIFICACAO_KEY")


def sem_credencial_de_servidor() -> None:
    import os

    for nome in CREDENCIAIS_SO_DA_API:
        os.environ.pop(nome, None)


@worker_init.connect
def _logs_do_worker(**_):
    # Antes de tudo, e antes de o pool nascer: os filhos herdam o ambiente.
    sem_credencial_de_servidor()
    # O mesmo JSON da API (`worker_hijack_root_logger=False` deixa a raiz
    # para nós).
    from .observabilidade import configurar_logs

    configurar_logs()


def _registrar_fim(tipo: str, job_id: str, tenant_id: str, estado: str, inicio: float,
                   tentativa: int) -> str:
    """Uma linha por execução do job: o "R/E/D" da fila, sem token nem
    dado de documento. Devolve o estado, para encadear no `return`."""
    from .observabilidade import METRICAS, pseudonimo

    METRICAS.job(tipo=tipo, estado=estado)
    _log.info("job", extra={"evento": "job", "tipo": tipo, "job_id": job_id, "estado": estado,
                            "tentativa": tentativa, "tenant": pseudonimo(tenant_id),
                            "duracao_ms": round((time.monotonic() - inicio) * 1000, 1)})
    return estado


class FilaCelery:
    def __init__(self, app: Celery = celery) -> None:
        self._app = app

    def enfileirar(self, *, job_id: str, token: str, tenant_id: str,
                   auth_user_id: str, secretaria_id: str | None,
                   usuario_id: str = "", tarefa: str = "coleta",
                   validade_s: int | None = None, espera_s: int | None = None) -> None:
        # Com sessão própria do lote (ADR-012), o aviso vale o prazo da
        # sessão (o worker renova o token); sem ela, o do token do pedido.
        expira = expiracao_do_token(token)
        validade = validade_s or (max(1, int(expira - time.time())) if expira else 600)
        args = [job_id, token, tenant_id, auth_user_id, secretaria_id]
        if tarefa in ("relatorio", "elaboracao"):
            args.append(usuario_id)
        self._app.send_task(
            TAREFAS[tarefa], args=args,
            argsrepr=f"('{job_id}', '<token>', '{tenant_id}')", kwargsrepr="{}",
            expires=validade, countdown=espera_s)


def _espera(tentativa: int) -> int:
    return min(60, 2 ** tentativa * 5) + random.randint(0, 5)


def _fontes_da_configuracao(fontes_coleta: str):
    """`padrao` = as do domínio (flags); `nenhuma` = sem fonte; `indice` = só
    o índice do PNCP, lido com o JWT do usuário (pilha de teste)."""
    if fontes_coleta == "nenhuma":
        return []
    if fontes_coleta == "indice":
        from src.precos import repositorio
        from src.precos.pncp_indice import PNCPIndice

        return [PNCPIndice(repositorio.buscar_indice_pncp,
                           repositorio.buscar_indice_pncp_novos)]
    return None


def _pecas_do_lote(config):
    """Cofre e Auth público da sessão própria do lote (sem Redis: nenhum)."""
    from .sessao_lote import AuthPublico, CofreRedis

    if not config.redis_url:
        return None, None
    return CofreRedis(config.redis_url), AuthPublico(config.supabase_url,
                                                      config.supabase_chave_publica)


@celery.task(name=NOME_TAREFA, bind=True, max_retries=MAX_TENTATIVAS)
def coletar_precos(self, job_id: str, token: str, tenant_id: str, auth_user_id: str,
                   secretaria_id: str | None, transitorias: int = 0) -> str:
    from .coleta_worker import Reenfileirar, executar_coleta
    from .sessao_lote import DURACAO_MAXIMA_S

    config = carregar()
    from src.streamlit_opcional import configurar_supabase

    configurar_supabase(config.supabase_url, config.supabase_chave_publica)
    rest = ClienteRest(config.supabase_url, config.supabase_chave_publica)
    fontes = _fontes_da_configuracao(config.fontes_coleta)
    cofre, auth = _pecas_do_lote(config)
    inicio, tentativa = time.monotonic(), self.request.retries + 1

    def fim(estado: str) -> str:
        return _registrar_fim("coleta_precos", job_id, tenant_id, estado, inicio, tentativa)

    def continuar(token_novo: str, espera: int | None = None, transitorias_: int = 0) -> None:
        # o MESMO job, num aviso novo: a fatia seguinte ou a nova tentativa
        self.app.send_task(NOME_TAREFA, args=[job_id, token_novo, tenant_id, auth_user_id,
                                              secretaria_id, transitorias_],
                           argsrepr=f"('{job_id}', '<token>', '{tenant_id}')", kwargsrepr="{}",
                           expires=DURACAO_MAXIMA_S, countdown=espera)

    try:
        return fim(executar_coleta(
            job_id=job_id, token=token, tenant_id=tenant_id, auth_user_id=auth_user_id,
            secretaria_id=secretaria_id, rest=rest, cofre=cofre, auth=auth,
            continuar=continuar, dono=str(self.request.id or job_id),
            tentativa_transitoria=transitorias, fontes=fontes,
            paralelo=config.coleta_paralelo))
    except Reenfileirar as pedido:
        # sessão própria: falha recuperável volta à fila com espera, sem
        # gastar o `retries` do Celery e sem marcar o job como falho
        # o token do aviso não importa: o worker lê o par atual do cofre
        continuar(token, pedido.espera, transitorias + 1)
        return fim("retry")
    except (ErroTransitorio, ErroApi) as exc:
        if isinstance(exc, ErroApi) and exc.status == 401:
            # Token vencido no caminho: não há com que escrever no job.
            _log.warning("job_token_vencido job=%s", job_id)
            return fim("failed")
        if self.request.retries >= MAX_TENTATIVAS:
            try:
                atualizar_job(rest, token, job_id, estado="failed",
                              erro_codigo="DATABASE_UNAVAILABLE", concluido_em=_agora_iso())
            except Exception:  # noqa: BLE001
                _log.error("job_sem_registro_de_falha job=%s", job_id)
            return fim("failed")
        fim("retry")
        raise self.retry(exc=exc, countdown=_espera(self.request.retries)) from None
    finally:
        rest.fechar()


# ---------------------------------------------------------------------------
# Zelador (ADR-012): lote com sessão própria parado sem executor volta à fila.
# Roda no processo principal do worker, numa thread, a cada 5 min.
# ---------------------------------------------------------------------------
def _zelador() -> None:
    from .coleta_worker import ZELADOR_INTERVALO_S, zelar
    from .sessao_lote import DURACAO_MAXIMA_S

    config = carregar()
    cofre, auth = _pecas_do_lote(config)
    if cofre is None:
        return
    while True:
        time.sleep(ZELADOR_INTERVALO_S)
        rest = ClienteRest(config.supabase_url, config.supabase_chave_publica)
        try:
            def reenfileirar(job: dict, token_job: str) -> None:
                extra = (cofre.ler(str(job["id"])) or {})
                celery.send_task(NOME_TAREFA, args=[str(job["id"]), token_job,
                                                    str(job.get("tenant_id") or ""),
                                                    str(job.get("auth_user_id") or ""),
                                                    extra.get("secretaria_id"), 0],
                                 argsrepr=f"('{job['id']}', '<token>')", kwargsrepr="{}",
                                 expires=DURACAO_MAXIMA_S)

            zelar(cofre=cofre, auth=auth, rest=rest, reenfileirar=reenfileirar)
        except Exception:  # noqa: BLE001 — o zelador nunca derruba o worker
            _log.warning("zelador_falhou")
        finally:
            rest.fechar()


@worker_ready.connect
def _ligar_zelador(**_):
    import threading

    threading.Thread(target=_zelador, daemon=True, name="zelador-lotes").start()


@celery.task(name=NOME_TAREFA_RELATORIO, bind=True, max_retries=MAX_TENTATIVAS)
def emitir_relatorio(self, job_id: str, token: str, tenant_id: str, auth_user_id: str,
                     secretaria_id: str | None, usuario_id: str = "") -> str:
    """Gera um relatório (P04d). O arquivo fica no MESMO Redis da fila,
    30 min; a prova da emissão fica no banco (0029)."""
    from .artefatos import DepositoRedis
    from .relatorios import processar_relatorio
    from src.streamlit_opcional import configurar_supabase

    config = carregar()
    configurar_supabase(config.supabase_url, config.supabase_chave_publica)
    rest = ClienteRest(config.supabase_url, config.supabase_chave_publica)
    inicio, tentativa = time.monotonic(), self.request.retries + 1

    def fim(estado: str) -> str:
        return _registrar_fim("relatorio_precos", job_id, tenant_id, estado, inicio, tentativa)

    try:
        return fim(processar_relatorio(job_id=job_id, token=token, tenant_id=tenant_id,
                                       auth_user_id=auth_user_id, secretaria_id=secretaria_id,
                                       usuario_id=usuario_id, rest=rest,
                                       deposito=DepositoRedis(config.redis_url)))
    except (ErroTransitorio, ErroApi) as exc:
        if isinstance(exc, ErroApi) and exc.status == 401:
            _log.warning("job_token_vencido job=%s", job_id)
            return fim("failed")
        if self.request.retries >= MAX_TENTATIVAS:
            try:
                atualizar_job(rest, token, job_id, estado="failed",
                              erro_codigo="DATABASE_UNAVAILABLE", concluido_em=_agora_iso())
            except Exception:  # noqa: BLE001
                _log.error("job_sem_registro_de_falha job=%s", job_id)
            return fim("failed")
        fim("retry")
        raise self.retry(exc=exc, countdown=_espera(self.request.retries)) from None
    finally:
        rest.fechar()


@celery.task(name=NOME_TAREFA_ELABORACAO, bind=True, max_retries=MAX_TENTATIVAS)
def elaborar_documento(self, job_id: str, token: str, tenant_id: str, auth_user_id: str,
                       secretaria_id: str | None, usuario_id: str = "") -> str:
    """Gera um documento do processo por IA. O token é o do dono: o worker
    continua sem credencial de servidor, e quem autoriza a gravação é o RLS."""
    from src.streamlit_opcional import configurar_supabase

    from .elaboracao import processar_elaboracao

    config = carregar()
    configurar_supabase(config.supabase_url, config.supabase_chave_publica)
    rest = ClienteRest(config.supabase_url, config.supabase_chave_publica)
    inicio, tentativa = time.monotonic(), self.request.retries + 1

    def fim(estado: str) -> str:
        return _registrar_fim("elaboracao_documento", job_id, tenant_id, estado, inicio, tentativa)

    try:
        return fim(processar_elaboracao(job_id=job_id, token=token, tenant_id=tenant_id,
                                        auth_user_id=auth_user_id, secretaria_id=secretaria_id,
                                        usuario_id=usuario_id, rest=rest))
    except (ErroTransitorio, ErroApi) as exc:
        if isinstance(exc, ErroApi) and exc.status == 401:
            _log.warning("job_token_vencido job=%s", job_id)
            return fim("failed")
        if self.request.retries >= MAX_TENTATIVAS:
            try:
                atualizar_job(rest, token, job_id, estado="failed",
                              erro_codigo="DATABASE_UNAVAILABLE", concluido_em=_agora_iso())
            except Exception:  # noqa: BLE001
                _log.error("job_sem_registro_de_falha job=%s", job_id)
            return fim("failed")
        fim("retry")
        raise self.retry(exc=exc, countdown=_espera(self.request.retries)) from None
    finally:
        rest.fechar()
