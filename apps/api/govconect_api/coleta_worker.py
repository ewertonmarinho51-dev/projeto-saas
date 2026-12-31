"""
A execução da coleta no worker, com a sessão própria do lote (ADR-012).

Separado de `fila.py` para ser provado sem Celery nem Redis: a tarefa do
Celery só monta as peças (cofre, Auth público, fila) e chama
`executar_coleta`. As regras que moram aqui:

1. **Um executor por job.** Trava no Redis com batimento a cada 60 s
   (validade 3 min). Aviso repetido, continuação e zelador podem chegar
   juntos: só um processa, os outros saem sem tocar em nada. Worker que
   morre solta a trava em até 3 min.
2. **Fatias.** O lote roda em fatias de `coleta.FATIA_S`; acabou a fatia, o
   próximo aviso continua do estado gravado (o Celery mata a tarefa em 1 h).
3. **Falha recuperável não encerra o lote** (com sessão própria): banco,
   rede ou Auth fora devolvem o lote à fila com espera crescente; esgotadas
   as tentativas imediatas, o job continua `running` e o zelador o retoma.
   Só param o lote: regra do domínio, cotação imutável, sessão revogada
   (senha trocada, conta bloqueada) ou o prazo máximo da sessão.
4. **Zelador.** No worker, a cada `ZELADOR_INTERVALO_S`, procura lote com
   sessão própria no cofre, sem executor e sem sinal de vida há
   `PARADO_S`, e o devolve à fila. Lote terminado tem a sessão encerrada.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from typing import Callable

from . import coleta
from . import vigilia as vig
from .erros import ErroApi
from .sessao_lote import (AuthPublico, Cofre, Credencial, RenovacaoIndisponivel,
                          SessaoEncerrada)

_log = logging.getLogger("govconect_api")

TRAVA_S = 180
BATIMENTO_S = 60
ZELADOR_INTERVALO_S = 300
PARADO_S = 6 * 60
REENFILEIRADO_S = 20 * 60
# Esperas das novas tentativas imediatas de falha recuperável (s).
ESPERAS_TRANSITORIAS = (15, 30, 60, 120, 240, 300)


class Reenfileirar(Exception):
    """A tarefa do Celery deve agendar a mesma execução daqui a `espera` s."""

    def __init__(self, espera: int) -> None:
        super().__init__(f"reenfileirar em {espera} s")
        self.espera = espera


class _Batimento:
    """Renova a trava do job enquanto a execução vive."""

    def __init__(self, cofre: Cofre, job_id: str, dono: str) -> None:
        self._cofre, self._job, self._dono = cofre, job_id, dono
        self._parar = threading.Event()
        self._thread = threading.Thread(target=self._bater, daemon=True,
                                        name=f"batimento-{job_id[:8]}")

    def _bater(self) -> None:
        while not self._parar.wait(BATIMENTO_S):
            try:
                self._cofre.renovar_trava(self._job, self._dono, TRAVA_S)
            except Exception:  # noqa: BLE001 — Redis fora: a trava vence sozinha
                _log.warning("batimento_falhou job=%s", self._job)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *_):
        self._parar.set()
        self._thread.join(timeout=5)


def executar_coleta(*, job_id: str, token: str, tenant_id: str, auth_user_id: str,
                    secretaria_id: str | None, rest, cofre: Cofre | None,
                    auth: AuthPublico | None, continuar: Callable[..., None],
                    dono: str, tentativa_transitoria: int = 0,
                    fontes: list | None = None, paralelo: int = 1,
                    fatia_s: float | None = coleta.FATIA_S,
                    agora: Callable[[], float] = time.time,
                    dormir: Callable[[float], None] = time.sleep) -> str:
    """Roda uma execução (fatia) do job. Devolve o estado: final gravado,
    `coleta.CONTINUAR` (já reenfileirado) ou "ocupado" (outro executor).

    `continuar(token, espera=None)` põe o próximo aviso do MESMO job na
    fila — com espera, a próxima conferência da vigília (`vigilia.py`).
    Levanta `Reenfileirar` para falha recuperável com espera; a tarefa
    decide o agendamento (`countdown`)."""
    credencial = Credencial(job_id, token, cofre=cofre, auth=auth, agora=agora)
    if not credencial.propria:
        # Sem sessão própria: o comportamento antigo, inteiro.
        return coleta.processar_job(job_id=job_id, token=token, tenant_id=tenant_id,
                                    auth_user_id=auth_user_id, secretaria_id=secretaria_id,
                                    rest=rest, fontes=fontes, agora=agora, dormir=dormir,
                                    credencial=credencial, paralelo=paralelo)
    if not cofre.travar(job_id, dono, TRAVA_S):
        _log.info("job_ja_em_execucao job=%s", job_id)
        return "ocupado"
    estado = ""
    vigia = vig.Vigia(cofre, job_id, agora=agora)
    try:
        with _Batimento(cofre, job_id, dono):
            estado = coleta.processar_job(
                job_id=job_id, token=token, tenant_id=tenant_id, auth_user_id=auth_user_id,
                secretaria_id=secretaria_id, rest=rest, fontes=fontes, agora=agora,
                dormir=dormir, credencial=credencial, paralelo=paralelo, fatia_s=fatia_s,
                ha_espera=cofre.ha_espera, vigia=vigia)
        if estado == coleta.CONTINUAR:
            continuar(credencial.token())
            return estado
        if vigia.espera_s is not None:
            # a próxima conferência da vigília: o job já está concluído e a
            # sessão própria do lote continua (o `finally` não a encerra)
            continuar(credencial.token(), vigia.espera_s)
        return estado
    except coleta.ErroGravacaoDoJob as exc:
        _log.error("job_recusado_pelo_banco job=%s erro=%s", job_id, exc)
        estado = "failed"
        _gravar_falha(rest, credencial, job_id, "JOB_STATE_REJECTED")
        return estado
    except SessaoEncerrada as exc:
        _log.warning("sessao_lote_encerrada job=%s motivo=%s", job_id, exc)
        estado = "failed"
        _gravar_falha(rest, credencial, job_id, "SESSION_REVOKED")
        return estado
    except (coleta.ErroTransitorio, RenovacaoIndisponivel, ErroApi) as exc:
        if isinstance(exc, ErroApi) and exc.status not in (401, 429, 502, 503, 504):
            estado = "failed"
            _gravar_falha(rest, credencial, job_id, exc.code or "BAD_REQUEST")
            return estado
        # Recuperável: o lote NÃO falha. Volta à fila com espera; depois das
        # imediatas, fica para o zelador (o job segue `running`).
        _log.warning("coleta_transitoria job=%s tentativa=%s erro=%s", job_id,
                     tentativa_transitoria, type(exc).__name__)
        if tentativa_transitoria < len(ESPERAS_TRANSITORIAS):
            raise Reenfileirar(ESPERAS_TRANSITORIAS[tentativa_transitoria]) from None
        return coleta.CONTINUAR
    finally:
        if vigia.encerrar_sessao or (estado in coleta.ESTADOS_FINAIS
                                     and not vigia.manter_sessao):
            try:
                credencial.encerrar()
            except Exception:  # noqa: BLE001 — a sessão vence sozinha em 12 h
                _log.warning("sessao_lote_sem_encerrar job=%s", job_id)
        cofre.soltar(job_id, dono)


def _gravar_falha(rest, credencial, job_id: str, codigo: str) -> None:
    try:
        coleta.atualizar_job(rest, credencial, job_id, estado="failed", erro_codigo=codigo,
                             concluido_em=coleta._agora_iso())  # noqa: SLF001
    except Exception:  # noqa: BLE001
        _log.error("job_sem_registro_de_falha job=%s", job_id)


def _instante(valor) -> float | None:
    try:
        return datetime.fromisoformat(str(valor).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def zelar(*, cofre: Cofre, auth: AuthPublico, rest,
          reenfileirar: Callable[[dict, str], None],
          agora: Callable[[], float] = time.time) -> list[str]:
    """Uma passada do zelador. Devolve os jobs devolvidos à fila."""
    devolvidos = []
    for job_id in cofre.jobs():
        if cofre.travado(job_id):
            continue          # alguém está executando
        credencial = Credencial(job_id, "", cofre=cofre, auth=auth, agora=agora)
        if not credencial.propria:
            continue
        try:
            r = rest.requisitar(credencial.token(), "GET", coleta.TABELA_JOBS, params={
                "select": "id,estado,tenant_id,auth_user_id,atualizado_em,criado_em",
                "id": f"eq.{job_id}"})
        except SessaoEncerrada:
            cofre.apagar(job_id)
            continue
        except Exception:  # noqa: BLE001 — Auth/banco fora: próxima passada
            continue
        if r.status != 200 or not r.dados:
            if r.status == 200:
                cofre.apagar(job_id)    # job sumiu ou fora do acesso: nada a fazer
            continue
        job = r.dados[0]
        # Vigília: decide o registro do cofre, não a linha (editável pelo
        # dono). Na espera, nada a fazer; aviso perdido (worker reiniciado)
        # volta depois da hora marcada; o prazo vencido também vai (o aviso
        # encerra a vigília e grava o espelho). Sem registro, a regra antiga.
        registro = vig.Vigia(cofre, job_id, agora=agora).registro()
        if registro is not None:
            if agora() < registro["proxima"] + PARADO_S:
                continue
            if not cofre.marcar(job_id, REENFILEIRADO_S):
                continue
            reenfileirar(job, credencial.token())
            devolvidos.append(job_id)
            _log.warning("zelador_reenfileirou_vigilia job=%s", job_id)
            continue
        if job.get("estado") in coleta.ESTADOS_FINAIS:
            try:
                credencial.encerrar()
            except Exception:  # noqa: BLE001
                pass
            continue
        visto = _instante(job.get("atualizado_em") or job.get("criado_em"))
        if visto is not None and agora() - visto < PARADO_S:
            continue
        if not cofre.marcar(job_id, REENFILEIRADO_S):
            continue
        reenfileirar(job, credencial.token())
        devolvidos.append(job_id)
        _log.warning("zelador_reenfileirou job=%s", job_id)
    return devolvidos
