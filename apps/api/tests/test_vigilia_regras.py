"""
Vigília do lote — as REGRAS, sem FastAPI nem rede (`govconect_api.vigilia`).

O que se prova aqui: prazo e limites, a conferência que recusa registro
adulterado, o espelho saneado que a API devolve, a espera entre
conferências e o PIOR CASO do agendador num modelo de tempo. O caminho do
worker, do zelador e da API está em `test_vigilia.py`.

O modelo de latência é do AGENDADOR: não mede importação, fila do worker
nem produção. Antes/depois em produção é medição separada (canário).
"""

import random
import re
from pathlib import Path

import pytest

from govconect_api import vigilia as vig

JOB = "abababab-0000-4000-8000-000000000001"
P = "dddddddd-0000-4000-8000-000000000001"
TENANT = "11111111-0000-4000-8000-000000000001"
USUARIO = "22222222-0000-4000-8000-000000000001"
AGORA = 1_800_000_000.0


def _registro(**extra):
    base = vig.abrir(job_id=JOB, pesquisa_id=P, tenant_id=TENANT, auth_user_id=USUARIO,
                     agora=AGORA, limite_da_sessao=AGORA + 12 * 3600, aguardando=7)
    return {**base, **extra}


def _job(**extra):
    return {"id": JOB, "recurso_id": P, "tenant_id": TENANT, "auth_user_id": USUARIO,
            "estado": "succeeded", **extra}


# ---------------------------------------------------------------------------
# Abertura: prazo dentro da sessão própria
# ---------------------------------------------------------------------------
def test_prazo_e_o_menor_entre_a_duracao_e_o_fim_da_sessao_menos_a_margem():
    longa = vig.abrir(job_id=JOB, pesquisa_id=P, tenant_id=TENANT, auth_user_id=USUARIO,
                      agora=AGORA, limite_da_sessao=AGORA + 12 * 3600, aguardando=3)
    assert longa["ate"] == AGORA + vig.DURACAO_S
    curta = vig.abrir(job_id=JOB, pesquisa_id=P, tenant_id=TENANT, auth_user_id=USUARIO,
                      agora=AGORA, limite_da_sessao=AGORA + 3 * 3600, aguardando=3)
    assert curta["ate"] == AGORA + 3 * 3600 - vig.MARGEM_DA_SESSAO_S
    assert curta["proxima"] == AGORA + vig.BASE_S and curta["rodadas"] == 0


@pytest.mark.parametrize("limite", [None, 0, AGORA + vig.MARGEM_DA_SESSAO_S + vig.BASE_S - 1])
def test_sem_sessao_ou_sem_tempo_para_uma_conferencia_nao_abre(limite):
    assert vig.abrir(job_id=JOB, pesquisa_id=P, tenant_id=TENANT, auth_user_id=USUARIO,
                     agora=AGORA, limite_da_sessao=limite, aguardando=3) is None


# ---------------------------------------------------------------------------
# Autoridade: cofre × aviso × linha do job
# ---------------------------------------------------------------------------
def test_mesma_vigilia_confere():
    assert vig.confere(_registro(), job_id=JOB, job=_job(), tenant_id=TENANT,
                       auth_user_id=USUARIO)


@pytest.mark.parametrize("onde,campo,valor", [
    ("job", "recurso_id", "eeeeeeee-0000-4000-8000-000000000009"),   # outra cotação
    ("job", "tenant_id", "99999999-0000-4000-8000-000000000009"),
    ("job", "auth_user_id", "88888888-0000-4000-8000-000000000009"),
    ("job", "id", "cdcdcdcd-0000-4000-8000-000000000009"),
    ("aviso", "tenant_id", "99999999-0000-4000-8000-000000000009"),
    ("aviso", "auth_user_id", "88888888-0000-4000-8000-000000000009"),
    ("registro", "pesquisa_id", "eeeeeeee-0000-4000-8000-000000000009"),
    ("registro", "job_id", "cdcdcdcd-0000-4000-8000-000000000009"),
])
def test_qualquer_divergencia_recusa(onde, campo, valor):
    registro, job, aviso = _registro(), _job(), {"tenant_id": TENANT, "auth_user_id": USUARIO}
    {"job": job, "aviso": aviso, "registro": registro}[onde][campo] = valor
    assert not vig.confere(registro, job_id=JOB, job=job, **aviso)


@pytest.mark.parametrize("bruto", [
    None, [], "texto", {"job_id": JOB},
    {**_registro(), "ate": "amanhã"}, {**_registro(), "proxima": None},
])
def test_registro_ilegivel_nao_vale(bruto):
    assert vig.valido(bruto) is None


def test_registro_valido_normaliza_contadores():
    lido = vig.valido({**_registro(), "rodadas": -5, "melhoraram": "3"})
    assert lido["rodadas"] == 0 and lido["melhoraram"] == 3


class _CofreFalso:
    def __init__(self, quebrar=False):
        self.d, self.quebrar = {}, quebrar

    def guardar_vigilia(self, job_id, dados, validade_s):
        if self.quebrar:
            raise ConnectionError("redis fora")
        self.d[job_id] = (dict(dados), validade_s)

    def ler_vigilia(self, job_id):
        if self.quebrar:
            raise ConnectionError("redis fora")
        par = self.d.get(job_id)
        return dict(par[0]) if par else None

    def apagar_vigilia(self, job_id):
        if self.quebrar:
            raise ConnectionError("redis fora")
        self.d.pop(job_id, None)


def test_cofre_fora_ou_chave_perdida_e_sem_vigilia_nunca_erro():
    assert vig.Vigia(_CofreFalso(quebrar=True), JOB).registro() is None
    assert vig.Vigia(_CofreFalso(), JOB).registro() is None
    vig.Vigia(_CofreFalso(quebrar=True), JOB).apagar()     # não levanta


def test_registro_vive_ate_o_prazo_e_mais_uma_espera():
    cofre = _CofreFalso()
    vig.Vigia(cofre, JOB, agora=lambda: AGORA).guardar(_registro())
    _, validade = cofre.d[JOB]
    assert validade == int(vig.DURACAO_S) + vig.MAXIMA_S


# ---------------------------------------------------------------------------
# Espera entre conferências
# ---------------------------------------------------------------------------
def test_espera_volta_a_base_quando_melhora_e_dobra_ate_o_teto_quando_nao():
    assert vig.proxima_espera(vig.MAXIMA_S, melhoraram=2, duracao_s=60) == vig.BASE_S
    assert vig.proxima_espera(vig.BASE_S, melhoraram=0, duracao_s=60) == min(
        vig.MAXIMA_S, 2 * vig.BASE_S)
    esperas, espera = [], vig.BASE_S
    for _ in range(6):
        espera = vig.proxima_espera(espera, melhoraram=0, duracao_s=60)
        esperas.append(espera)
    assert max(esperas) == vig.MAXIMA_S and esperas == sorted(esperas)


def test_espera_nunca_e_menor_que_a_rodada_nem_maior_que_o_teto():
    assert vig.proxima_espera(vig.BASE_S, melhoraram=1, duracao_s=30 * 60) == 30 * 60
    assert vig.proxima_espera(vig.BASE_S, melhoraram=1, duracao_s=5 * 3600) == vig.MAXIMA_S


def test_teto_da_espera_fica_abaixo_do_visibility_timeout_do_broker():
    """Espera maior que o `visibility_timeout` faria o Redis reentregar o
    aviso agendado antes da hora (duplicata). Lido do próprio `fila.py`."""
    texto = (Path(vig.__file__).parent / "fila.py").read_text(encoding="utf-8")
    visibilidade = int(re.search(r'"visibility_timeout":\s*(\d+)', texto).group(1))
    assert vig.MAXIMA_S < visibilidade


# ---------------------------------------------------------------------------
# Espelho: o que a API devolve (a linha é do cliente)
# ---------------------------------------------------------------------------
def test_espelho_saneia_o_que_o_dono_escreveu():
    sujo = {"fase": "aguardando", "ate": "2026-12-29T12:00:00Z", "proxima": "<script>",
            "rodadas": True, "aguardando": -1, "melhoraram": 10**9, "fim": "rm -rf",
            "token": "segredo", "itens": ["a"] * 1000}
    limpo = vig.exibivel(sujo)
    assert limpo == {"fase": "aguardando", "ate": "2026-12-29T12:00:00+00:00",
                     "proxima": None, "rodadas": 0, "aguardando": 0, "melhoraram": 100_000}


@pytest.mark.parametrize("bruto", [None, "x", {"fase": "rodando"}, {"fase": 1}])
def test_espelho_desconhecido_some(bruto):
    assert vig.exibivel(bruto) is None


def test_espelho_de_vigilia_encerrada_leva_o_motivo_e_nao_a_proxima():
    espelho = vig.espelho(_registro(rodadas=4, melhoraram=2), vig.ENCERRADA, "prazo")
    assert espelho["fim"] == "prazo" and espelho["proxima"] is None
    assert vig.exibivel(espelho)["fim"] == "prazo"


# ---------------------------------------------------------------------------
# Pior caso do AGENDADOR (modelo de tempo, não produção)
# ---------------------------------------------------------------------------
def _simular(chegada: float, duracoes, melhoras) -> float | None:
    """MODELO: `chegada` é o instante (s desde a abertura) a partir do qual
    a sonda passaria a ver o preço — hipótese, não carimbo medido. Devolve
    o tempo até o INÍCIO da rodada que o vê (a sonda roda no começo da
    rodada). None: a vigília acabou antes. Sem fila de outros jobs, sem
    tempo de importação, sem a busca do item dentro da rodada."""
    t, espera, ate = vig.BASE_S, vig.BASE_S, vig.DURACAO_S
    for duracao, melhorou in zip(duracoes, melhoras):
        if t >= ate:
            return None
        if t >= chegada:
            return t - chegada
        t += duracao
        espera = vig.proxima_espera(espera, melhorou, duracao)
        if t + espera >= ate:
            return None
        t += espera
    return None


def test_pior_caso_do_agendador_e_rodada_mais_teto_da_espera():
    sorteio = random.Random(29122026)
    pior, duracao_max = 0.0, 0.0
    for _ in range(3000):
        duracoes = [sorteio.uniform(20, 45 * 60) for _ in range(vig.RODADAS_MAX)]
        melhoras = [sorteio.random() < 0.3 for _ in range(vig.RODADAS_MAX)]
        chegada = sorteio.uniform(0, vig.DURACAO_S)
        atraso = _simular(chegada, duracoes, melhoras)
        if atraso is not None:
            pior = max(pior, atraso)
            duracao_max = max(duracao_max, max(duracoes))
    # o preço que chega logo depois da sonda espera a rodada inteira e a
    # maior espera; fora da janela da vigília, volta a depender da pessoa
    assert pior <= 45 * 60 + vig.MAXIMA_S
    assert pior > vig.MAXIMA_S            # o teto é alcançado: não é "≤ 55 min"
