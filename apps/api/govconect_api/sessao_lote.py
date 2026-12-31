"""
Sessão própria do lote de cotação (ADR-012, 28/11/2026).

O problema, medido em produção: o worker rodava a cotação com o token do
usuário, que vence em 1 h. Na cotação real de 383 itens, todo lote morreu
entre 22 e 34 itens (`SESSION_EXPIRED` em 9–26/11; `DATABASE_UNAVAILABLE`
em 27/11, quando o token venceu no meio de um item e o 401 foi tratado
como banco fora). A retomada dependia da tela aberta: navegador fechado,
cotação parada.

A correção: ao pedir o lote, a API abre uma sessão NOVA do Auth para a
PRÓPRIA conta que pediu (`AdminDoAuth.sessao_do_lote`). O job tem o seu par
de tokens; o worker renova o token de acesso sozinho com o token de
renovação, que mora no Redis interno (mesma confiança do aviso da fila,
ADR-004/007) e roda a cada renovação. O RLS continua sendo o do usuário:
nada aqui atravessa permissão. No fim do lote, a sessão é encerrada no
Auth (`logout?scope=local`) e apagada do cofre.

Limites, de propósito:
* a sessão do lote dura no máximo `DURACAO_MAXIMA_S` (12 h);
* trocar a senha (`signOut global`) ou bloquear a conta encerra também a
  sessão do lote: a renovação falha e o job para com `SESSION_REVOKED`;
* o cofre guarda o par por job, nunca em log; a chave expira sozinha.
"""

from __future__ import annotations

import base64
import json
import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable, Protocol

import httpx

_log = logging.getLogger("govconect_api")

DURACAO_MAXIMA_S = 12 * 3600
# Renova antes de o token entrar na zona em que um item longo (até ~75 s
# por item nas fontes) terminaria com ele vencido.
MARGEM_DE_RENOVACAO_S = 300
PREFIXO = "govconect:lote"


class SessaoEncerrada(Exception):
    """A sessão do lote não renova mais (revogada, conta bloqueada,
    prazo máximo): o job para, com o que já fez gravado."""


class RenovacaoIndisponivel(Exception):
    """O Auth não respondeu agora (rede): tentar de novo mais tarde."""


def expiracao(token: str) -> float | None:
    """`exp` sem verificar assinatura (quem emitiu foi o Auth, agora)."""
    try:
        carga = token.split(".")[1]
        return float(json.loads(base64.urlsafe_b64decode(carga + "=" * (-len(carga) % 4)))["exp"])
    except Exception:  # noqa: BLE001
        return None


# A lista do Celery no Redis (a fila padrão, a única que o worker consome).
FILA_DO_WORKER = "celery"


class Cofre(Protocol):
    def guardar(self, job_id: str, dados: dict, validade_s: int) -> None: ...
    def ler(self, job_id: str) -> dict | None: ...
    def apagar(self, job_id: str) -> None: ...
    def jobs(self) -> list[str]: ...
    def travar(self, job_id: str, dono: str, validade_s: int) -> bool: ...
    def renovar_trava(self, job_id: str, dono: str, validade_s: int) -> bool: ...
    def soltar(self, job_id: str, dono: str) -> None: ...
    def travado(self, job_id: str) -> bool: ...
    def marcar(self, job_id: str, validade_s: int) -> bool: ...
    def ha_espera(self) -> bool: ...
    # Vigília do lote (`vigilia.py`): o estado que decide, fora do alcance
    # do cliente. Chave própria, ao lado da sessão do mesmo job.
    def guardar_vigilia(self, job_id: str, dados: dict, validade_s: int) -> None: ...
    def ler_vigilia(self, job_id: str) -> dict | None: ...
    def apagar_vigilia(self, job_id: str) -> None: ...


class CofreRedis:
    """Par de tokens do job e a trava de execução, no Redis da fila."""

    def __init__(self, redis_url: str) -> None:
        import redis

        self._r = redis.Redis.from_url(redis_url, socket_timeout=10)

    def ha_espera(self) -> bool:
        """Outro pedido aguarda o worker? Fila ilegível: segue o lote."""
        import redis

        try:
            return bool(self._r.llen(FILA_DO_WORKER))
        except redis.RedisError:
            return False

    @staticmethod
    def _sessao(job_id: str) -> str:
        return f"{PREFIXO}:{job_id}:sessao"

    @staticmethod
    def _trava(job_id: str) -> str:
        return f"{PREFIXO}:{job_id}:executando"

    def guardar(self, job_id: str, dados: dict, validade_s: int) -> None:
        self._r.set(self._sessao(job_id), json.dumps(dados), ex=max(1, int(validade_s)))

    def ler(self, job_id: str) -> dict | None:
        bruto = self._r.get(self._sessao(job_id))
        if not bruto:
            return None
        try:
            dados = json.loads(bruto)
        except ValueError:
            return None
        return dados if isinstance(dados, dict) else None

    def apagar(self, job_id: str) -> None:
        self._r.delete(self._sessao(job_id))

    def jobs(self) -> list[str]:
        saida = []
        for chave in self._r.scan_iter(match=f"{PREFIXO}:*:sessao", count=200):
            texto = chave.decode() if isinstance(chave, bytes) else str(chave)
            partes = texto.split(":")
            if len(partes) == 4:
                saida.append(partes[2])
        return saida

    def travar(self, job_id: str, dono: str, validade_s: int) -> bool:
        return bool(self._r.set(self._trava(job_id), dono, nx=True, ex=validade_s))

    def renovar_trava(self, job_id: str, dono: str, validade_s: int) -> bool:
        atual = self._r.get(self._trava(job_id))
        atual = atual.decode() if isinstance(atual, bytes) else atual
        if atual not in (None, dono):
            return False
        self._r.set(self._trava(job_id), dono, ex=validade_s)
        return True

    def soltar(self, job_id: str, dono: str) -> None:
        atual = self._r.get(self._trava(job_id))
        atual = atual.decode() if isinstance(atual, bytes) else atual
        if atual == dono:
            self._r.delete(self._trava(job_id))

    def travado(self, job_id: str) -> bool:
        return bool(self._r.exists(self._trava(job_id)))

    def marcar(self, job_id: str, validade_s: int) -> bool:
        """Marca "já reenfileirado pelo zelador" (NX): não empilha avisos."""
        return bool(self._r.set(f"{PREFIXO}:{job_id}:reenfileirado", "1", nx=True,
                                ex=validade_s))

    @staticmethod
    def _vigilia(job_id: str) -> str:
        return f"{PREFIXO}:{job_id}:vigilia"

    def guardar_vigilia(self, job_id: str, dados: dict, validade_s: int) -> None:
        self._r.set(self._vigilia(job_id), json.dumps(dados), ex=max(1, int(validade_s)))

    def ler_vigilia(self, job_id: str) -> dict | None:
        bruto = self._r.get(self._vigilia(job_id))
        if not bruto:
            return None
        try:
            dados = json.loads(bruto)
        except ValueError:
            return None
        return dados if isinstance(dados, dict) else None

    def apagar_vigilia(self, job_id: str) -> None:
        self._r.delete(self._vigilia(job_id))


class CofreMemoria:
    """O mesmo contrato, em memória (provas e pilha sem Redis)."""

    def __init__(self) -> None:
        self.dados: dict[str, tuple[dict, float]] = {}
        self.travas: dict[str, tuple[str, float]] = {}
        self.vigilias: dict[str, tuple[dict, float]] = {}
        self._lock = threading.Lock()
        self.espera = False

    def ha_espera(self):
        return self.espera

    def guardar(self, job_id, dados, validade_s):
        with self._lock:
            self.dados[job_id] = (dict(dados), time.time() + validade_s)

    def ler(self, job_id):
        with self._lock:
            par = self.dados.get(job_id)
            if not par or par[1] < time.time():
                return None
            return dict(par[0])

    def apagar(self, job_id):
        with self._lock:
            self.dados.pop(job_id, None)

    def jobs(self):
        with self._lock:
            return [j for j, (_, ate) in self.dados.items() if ate >= time.time()]

    def travar(self, job_id, dono, validade_s):
        with self._lock:
            atual = self.travas.get(job_id)
            if atual and atual[1] >= time.time():
                return False
            self.travas[job_id] = (dono, time.time() + validade_s)
            return True

    def renovar_trava(self, job_id, dono, validade_s):
        with self._lock:
            atual = self.travas.get(job_id)
            if atual and atual[1] >= time.time() and atual[0] != dono:
                return False
            self.travas[job_id] = (dono, time.time() + validade_s)
            return True

    def soltar(self, job_id, dono):
        with self._lock:
            atual = self.travas.get(job_id)
            if atual and atual[0] == dono:
                self.travas.pop(job_id, None)

    def travado(self, job_id):
        with self._lock:
            atual = self.travas.get(job_id)
            return bool(atual and atual[1] >= time.time())

    def marcar(self, job_id, validade_s):
        with self._lock:
            chave = f"marca:{job_id}"
            atual = self.travas.get(chave)
            if atual and atual[1] >= time.time():
                return False
            self.travas[chave] = ("1", time.time() + validade_s)
            return True

    def guardar_vigilia(self, job_id, dados, validade_s):
        with self._lock:
            self.vigilias[job_id] = (dict(dados), time.time() + validade_s)

    def ler_vigilia(self, job_id):
        with self._lock:
            par = self.vigilias.get(job_id)
            if not par or par[1] < time.time():
                return None
            return dict(par[0])

    def apagar_vigilia(self, job_id):
        with self._lock:
            self.vigilias.pop(job_id, None)


@dataclass
class AuthPublico:
    """Os dois endpoints públicos do Auth que o worker usa, com a chave
    PUBLICÁVEL: renovar o token e encerrar a sessão do lote."""
    supabase_url: str
    chave_publica: str
    transporte: httpx.BaseTransport | None = None

    def _cliente(self) -> httpx.Client:
        return httpx.Client(timeout=15.0, transport=self.transporte)

    def renovar(self, refresh_token: str) -> dict:
        try:
            with self._cliente() as c:
                r = c.post(f"{self.supabase_url}/auth/v1/token",
                           params={"grant_type": "refresh_token"},
                           json={"refresh_token": refresh_token},
                           headers={"apikey": self.chave_publica})
        except httpx.HTTPError as exc:
            raise RenovacaoIndisponivel("Auth inacessível") from exc
        if r.status_code >= 500 or r.status_code == 429:
            raise RenovacaoIndisponivel(f"Auth respondeu {r.status_code}")
        if r.status_code != 200:
            # 400/401/403: token de renovação revogado ou conta bloqueada.
            raise SessaoEncerrada(f"renovação recusada ({r.status_code})")
        try:
            dados = r.json()
        except ValueError:
            raise RenovacaoIndisponivel("resposta ilegível do Auth") from None
        acesso, renovacao = dados.get("access_token"), dados.get("refresh_token")
        if not (isinstance(acesso, str) and isinstance(renovacao, str)):
            raise RenovacaoIndisponivel("renovação incompleta")
        return {"access_token": acesso, "refresh_token": renovacao}

    def encerrar(self, access_token: str) -> None:
        try:
            with self._cliente() as c:
                c.post(f"{self.supabase_url}/auth/v1/logout", params={"scope": "local"},
                       headers={"apikey": self.chave_publica,
                                "Authorization": f"Bearer {access_token}"})
        except httpx.HTTPError:
            # A sessão vence sozinha; o cofre já some no fim do job.
            _log.warning("sessao_lote_sem_logout")


class Credencial:
    """O token que o job usa AGORA. Com sessão própria, renova sozinho;
    sem ela (sessão própria indisponível), é o token fixo do pedido, que
    vence — o comportamento antigo, com `SESSION_EXPIRED`."""

    def __init__(self, job_id: str, token_inicial: str, *, cofre: Cofre | None = None,
                 auth: AuthPublico | None = None,
                 agora: Callable[[], float] = time.time) -> None:
        self.job_id = job_id
        self._cofre = cofre
        self._auth = auth
        self._agora = agora
        self._lock = threading.Lock()
        guardado = cofre.ler(job_id) if cofre is not None else None
        self.propria = bool(guardado and auth is not None)
        self._acesso = (guardado or {}).get("access_token") or token_inicial
        self._renovacao = (guardado or {}).get("refresh_token") or ""
        self._limite = float((guardado or {}).get("limite") or 0) or None
        # o que mais o cofre guarda do job (secretaria do pedido, para o
        # zelador remontar o aviso) atravessa as renovações
        self.extra = {k: v for k, v in (guardado or {}).items()
                      if k not in ("access_token", "refresh_token", "limite")}

    @property
    def expira(self) -> float | None:
        return expiracao(self._acesso)

    @property
    def limite(self) -> float | None:
        """Fim da sessão própria do lote (prazo máximo), ou None."""
        return self._limite if self.propria else None

    def token(self, *, forcar: bool = False) -> str:
        """Token válido por pelo menos `MARGEM_DE_RENOVACAO_S` (com sessão
        própria). Sem sessão própria, devolve o token fixo."""
        with self._lock:
            if not self.propria:
                return self._acesso
            exp = expiracao(self._acesso) or 0
            if not forcar and exp - self._agora() > MARGEM_DE_RENOVACAO_S:
                return self._acesso
            if self._limite is not None and self._agora() >= self._limite:
                raise SessaoEncerrada("prazo máximo da sessão do lote")
            novo = self._auth.renovar(self._renovacao)
            # Grava o par NOVO antes de usá-lo: o de renovação antigo já foi
            # gasto, e um worker que caísse agora precisaria do novo.
            validade = int((self._limite or self._agora() + DURACAO_MAXIMA_S) - self._agora())
            self._cofre.guardar(self.job_id, {**self.extra, **novo, "limite": self._limite},
                                max(60, validade))
            self._acesso, self._renovacao = novo["access_token"], novo["refresh_token"]
            _log.info("sessao_lote_renovada", extra={"evento": "sessao_lote_renovada",
                                                     "job_id": self.job_id})
            return self._acesso

    def encerrar(self) -> None:
        """Fim do lote: encerra a sessão no Auth e apaga o cofre."""
        if not self.propria:
            return
        try:
            self._auth.encerrar(self._acesso)
        finally:
            self._cofre.apagar(self.job_id)
            self.propria = False


def guardar_sessao_nova(cofre: Cofre, job_id: str, par: dict, *,
                        secretaria_id: str | None = None,
                        agora: Callable[[], float] = time.time) -> None:
    limite = agora() + DURACAO_MAXIMA_S
    cofre.guardar(job_id, {"access_token": par["access_token"],
                           "refresh_token": par["refresh_token"],
                           "secretaria_id": secretaria_id, "limite": limite},
                  DURACAO_MAXIMA_S)
