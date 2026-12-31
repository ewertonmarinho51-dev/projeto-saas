"""
Vigília do lote (anexo 05 da missão, 29/12/2026).

Contexto observado na cotação de 383 itens (27–28/12/2026): entre lotes,
o item pendente só volta a ser conferido quando alguém pede outra
"Cotação automática" — não há conferência sozinha. Um PROXY da espera, na
coorte de 78 itens com referência nova casada a linha do índice do PNCP:
do `coletado_em` da linha no índice ao `criado_em` da referência no item,
p50 7,5 h, p95 15,6 h. Esses carimbos NÃO provam quando o preço ficou
consultável, nem a validade técnica da referência, nem que ela aparece na
cesta; valem só para os itens observados, e o intervalo não é atribuível
só à falta de clique (a importação, as regras mudadas em 28/12 e a sonda
também pesam). A métrica ponta a ponta — referência válida visível na
mesma cotação — segue sem medida: é o canário que a mede.

A vigília é o MESMO lote automático, repetido sozinho por algumas horas
depois de terminar, enquanto sobrar item pendente. A cada conferência,
`cotacoes.recorte_do_lote` decide quem volta (a sonda de novidade do
índice, o critério de sempre) e `cotacoes.pesquisar_em_lote` busca só
esses itens, com a decisão de pessoa preservada por `pesquisar_item`.
Nenhuma regra de seleção nova: mínimo de referências, CV e equivalência
são os do perfil. Liga por tenant com `precos_vigilia_lote` (governanca).

Autoridade
* O estado que DECIDE (job, cotação, tenant, usuário, prazo, próxima
  conferência, rodadas) mora no cofre do worker — o Redis que já guarda a
  sessão própria do lote, fora do alcance do cliente. O `resultado.vigilia`
  do job é ESPELHO para a tela: o dono pode reescrevê-lo pelo PostgREST
  (`api_jobs_edita`, 0031), e nada aqui o lê para decidir.
* Cada aviso confere cofre × aviso × job (mesmo job, cotação, tenant e
  usuário); divergência encerra a vigília sem conferir nada. Também a
  cada aviso: conta ativa, flag do tenant, cotação editável e nenhum lote
  mais novo na cotação (o pedido da pessoa sempre ganha).
* Limites: prazo ≤ `DURACAO_S` e ≤ fim da sessão própria menos margem;
  no máximo `RODADAS_MAX` rodadas; espera entre `BASE_S` e `MAXIMA_S`
  (abaixo do `visibility_timeout` do broker, que reentregaria o aviso).

Durabilidade efetiva
* Reinício do worker na espera: o aviso agendado volta pelo broker ou
  pelo zelador (`proxima` + `PARADO_S`). No meio da rodada: o próximo
  aviso recomputa o recorte pelo domínio — item já buscado na rodada só
  volta com preço ainda mais novo que a busca dele; referência é única
  por (item, fonte, id_externo).
* Aviso duplicado (broker, zelador): o registro do cofre diz a próxima
  conferência; aviso adiantado sai sem tocar em nada. Dois executores: a
  trava do job (`Cofre.travar`) deixa um só.
* Redis perdido (roda sem persistência: `--save '' --appendonly no`):
  perde-se a sessão própria e a vigília JUNTAS. Sem credencial não há como
  gravar em nome do usuário, e o worker não tem credencial de servidor
  (ADR-012). Nada é gravado; a API vê o espelho órfão, responde
  `interrompida` e registra `vigilia_interrompida` no log; a cotação volta
  ao comportamento de antes (a pessoa pede a cotação automática). É uma
  LACUNA: não é retomada automática.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Callable

_log = logging.getLogger("govconect.vigilia")

# Espera depois de uma rodada que deixou item pronto (s).
BASE_S = 20 * 60
# Teto da espera quando nada melhorou: dobra até aqui. Abaixo dos 3.700 s
# do `visibility_timeout` do broker (`fila.py`): espera maior faria o
# Redis reentregar o aviso agendado antes da hora.
MAXIMA_S = 55 * 60
# Duração máxima da vigília depois do fim do lote.
DURACAO_S = 11 * 3600
# A vigília termina antes da sessão própria do lote (12 h, `sessao_lote`).
MARGEM_DA_SESSAO_S = 30 * 60
RODADAS_MAX = 40
# Aviso que chega antes da hora (duplicado) sai sem fazer nada.
ADIANTADO_S = 60
# Rodada interrompida (fatia, outro pedido na fila): continua logo.
CONTINUAR_RODADA_S = 15

AGUARDANDO = "aguardando"
ENCERRADA = "encerrada"
INTERROMPIDA = "interrompida"
FASES = frozenset({AGUARDANDO, ENCERRADA, INTERROMPIDA})
FINS = frozenset({"atendidos", "prazo", "rodadas", "lote_novo", "cotacao_fechada",
                  "desligada", "conta_desativada", "divergente", "regra_do_dominio",
                  "sem_sessao", "sem_cofre"})
_CAMPOS = ("job_id", "pesquisa_id", "tenant_id", "auth_user_id")


def _iso(instante: float | None) -> str | None:
    if instante is None:
        return None
    return datetime.fromtimestamp(float(instante), timezone.utc).isoformat(timespec="seconds")


class Vigia:
    """A vigília de UM job, do lado do worker: o registro no cofre e o
    que a execução pede ao worker depois (agendar, manter ou encerrar a
    sessão própria do lote)."""

    def __init__(self, cofre, job_id: str, *, agora: Callable[[], float] = time.time) -> None:
        self._cofre = cofre
        self.job_id = job_id
        self._agora = agora
        self.espera_s: int | None = None
        self.manter_sessao = False
        self.encerrar_sessao = False

    # -- o que o worker faz depois ------------------------------------------
    def agendar(self, espera_s: float) -> None:
        self.espera_s = max(1, int(espera_s))
        self.manter_sessao, self.encerrar_sessao = True, False

    def manter(self) -> None:
        """Aviso adiantado: a cadeia certa segue; nada agendado daqui."""
        self.manter_sessao = True

    def encerrar(self) -> None:
        self.espera_s, self.manter_sessao, self.encerrar_sessao = None, False, True

    # -- o registro (autoridade) --------------------------------------------
    def registro(self) -> dict | None:
        """O registro do cofre, com os tipos conferidos — ou None."""
        try:
            bruto = self._cofre.ler_vigilia(self.job_id)
        except Exception:  # noqa: BLE001 — cofre ilegível = sem vigília
            _log.warning("vigilia_cofre_ilegivel job=%s", self.job_id)
            return None
        return valido(bruto)

    def guardar(self, registro: dict) -> None:
        # vive até o prazo e mais uma espera (o aviso do prazo ainda o lê)
        validade = int(registro["ate"] - self._agora()) + MAXIMA_S
        self._cofre.guardar_vigilia(self.job_id, registro, max(60, validade))

    def apagar(self) -> None:
        try:
            self._cofre.apagar_vigilia(self.job_id)
        except Exception:  # noqa: BLE001 — some sozinho pela validade
            _log.warning("vigilia_sem_apagar job=%s", self.job_id)


def valido(bruto) -> dict | None:
    if not isinstance(bruto, dict):
        return None
    try:
        registro = {c: str(bruto[c]) for c in _CAMPOS}
        for chave in ("desde", "ate", "proxima"):
            registro[chave] = float(bruto[chave])
        for chave in ("espera_s", "rodadas", "melhoraram", "aguardando"):
            registro[chave] = max(0, int(bruto.get(chave) or 0))
    except (KeyError, TypeError, ValueError):
        return None
    return registro


def abrir(*, job_id: str, pesquisa_id: str, tenant_id: str, auth_user_id: str,
          agora: float, limite_da_sessao: float | None, aguardando: int) -> dict | None:
    """O registro de uma vigília nova — ou None, se não sobra tempo de
    sessão para ao menos uma conferência."""
    if not limite_da_sessao:
        return None
    ate = min(agora + DURACAO_S, float(limite_da_sessao) - MARGEM_DA_SESSAO_S)
    if ate - agora < BASE_S:
        return None
    return {"job_id": job_id, "pesquisa_id": pesquisa_id, "tenant_id": tenant_id,
            "auth_user_id": auth_user_id, "desde": agora, "ate": ate,
            "proxima": agora + BASE_S, "espera_s": BASE_S, "rodadas": 0,
            "melhoraram": 0, "aguardando": max(0, int(aguardando))}


def confere(registro: dict, *, job_id: str, job: dict, tenant_id: str,
            auth_user_id: str) -> bool:
    """Cofre, aviso e linha do job falam da MESMA vigília? A linha é do
    cliente (RLS deixa o dono editá-la): qualquer divergência encerra."""
    return (registro["job_id"] == str(job_id) == str(job.get("id"))
            and registro["pesquisa_id"] == str(job.get("recurso_id"))
            and registro["tenant_id"] == str(tenant_id) == str(job.get("tenant_id"))
            and registro["auth_user_id"] == str(auth_user_id) == str(job.get("auth_user_id")))


def proxima_espera(anterior: int, melhoraram: int, duracao_s: float) -> int:
    """Rodada que deixou item pronto: volta em `BASE_S`. Sem melhora, a
    espera dobra até `MAXIMA_S`. Nunca menos que a própria rodada (o
    worker é um só) e nunca acima do teto."""
    espera = BASE_S if melhoraram else max(BASE_S, int(anterior or BASE_S) * 2)
    return int(min(MAXIMA_S, max(espera, duracao_s)))


def espelho(registro: dict, fase: str, fim: str | None = None) -> dict:
    """O que vai para `resultado.vigilia` (só exibição)."""
    return {"fase": fase, "ate": _iso(registro.get("ate")),
            "proxima": _iso(registro.get("proxima")) if fase == AGUARDANDO else None,
            "rodadas": int(registro.get("rodadas") or 0),
            "aguardando": int(registro.get("aguardando") or 0),
            "melhoraram": int(registro.get("melhoraram") or 0),
            **({"fim": fim} if fim in FINS else {})}


def exibivel(bruto) -> dict | None:
    """O espelho saneado para a API: só campos conhecidos, com tipo,
    limite e data reemitida. O dono pode ter escrito qualquer coisa."""
    if not isinstance(bruto, dict) or bruto.get("fase") not in FASES:
        return None
    saida: dict = {"fase": bruto["fase"]}
    for chave in ("ate", "proxima"):
        try:
            texto = str(bruto.get(chave) or "")
            saida[chave] = _iso(datetime.fromisoformat(texto.replace("Z", "+00:00"))
                                .timestamp()) if texto else None
        except ValueError:
            saida[chave] = None
    for chave in ("rodadas", "aguardando", "melhoraram"):
        valor = bruto.get(chave)
        saida[chave] = (min(100_000, valor) if isinstance(valor, int)
                        and not isinstance(valor, bool) and valor >= 0 else 0)
    if bruto.get("fim") in FINS:
        saida["fim"] = bruto["fim"]
    return saida


def itens_aguardando(pesquisa_id: str) -> list[str]:
    """Itens ativos ainda sem preço proposto defensável (o critério do
    domínio, `execucao.precisa_de_reprocesso`)."""
    from src.precos import cotacoes
    from src.precos import repositorio as repo
    from src.precos.execucao import precisa_de_reprocesso

    return [str(i["id"]) for i in cotacoes.ativos(repo.listar_itens(pesquisa_id))
            if precisa_de_reprocesso(i)]
