"""
Vigília do lote — worker, zelador e API (`vigilia.py`, `coleta._vigiar`).

PostgREST simulado, cofre em memória, Auth falso e o domínio substituído:
aqui se prova a ORQUESTRAÇÃO — abrir só com flag, sessão própria e item
pendente; o registro do cofre como única autoridade (o job é editável pelo
dono); aviso duplicado, dois executores, lote novo concorrente, rodada
interrompida e retomada sem item perdido nem buscado duas vezes; reinício
do worker (zelador) e perda do Redis (detecção, não retomada).

A preservação da decisão de pessoa sobre referências é da `pesquisar_item`
e está provada no domínio (`tests/test_reaproveita_referencias.py` e
afins); aqui se prova que a vigília só chega ao item por
`cotacoes.pesquisar_em_lote` no modo automático, sem outro caminho de
escrita.
"""

import time

import pytest

from govconect_api import coleta, coleta_worker, vigilia as vig
from govconect_api.sessao_lote import CofreMemoria
from src import db, governanca
from src.precos import cotacoes
from src.precos import repositorio as repo

from apoio_jwt import TENANT_A, USUARIO_A, PostgrestFalso
from test_coleta import JOB, P, _job
from test_sessao_lote import AuthFalso, _cofre_com_sessao

FLAG = governanca.FLAG_VIGILIA_LOTE
OUTRO = "eeeeeeee-0000-4000-8000-000000000009"


def _linha(**extra):
    return _job(**{"tenant_id": TENANT_A, "auth_user_id": USUARIO_A, **extra})


@pytest.fixture
def banco():
    return PostgrestFalso()


@pytest.fixture
def mundo(monkeypatch):
    """O domínio de mentira, com a regra que importa para a retomada: o
    item buscado numa rodada só volta ao recorte com preço MAIS NOVO que
    a busca dele (`novos`). `buscas` conta cada busca de cada item."""
    m = {"flags": {FLAG}, "pendentes": ["i2", "i3"], "novos": {"i2", "i3"},
         "buscas": [], "desfecho": "pronto_para_revisao", "erro": None,
         "editavel": True, "recortes": 0}

    monkeypatch.setattr(db, "flag_ativa", lambda nome: nome in m["flags"])

    def recorte(pesquisa_id, *, modo, item_ids=None, excluir=None, **opcoes):
        m["recortes"] += 1
        m["modo_do_recorte"] = modo
        return sorted(m["novos"])

    def passo(ctx, pesquisa_id, *, modo, tamanho, ja_tentados, item_ids=None, **opcoes):
        assert modo == "automatico"
        if m["erro"]:
            raise m["erro"]
        fila = [i for i in item_ids if i not in ja_tentados and i in m["novos"]]
        if not fila:
            return [], 0
        item = fila[0]
        ja_tentados.add(item)
        m["buscas"].append(item)
        m["novos"].discard(item)           # buscado: só volta com preço mais novo
        if m["desfecho"] == "pronto_para_revisao" and item in m["pendentes"]:
            m["pendentes"].remove(item)
        return [type("R", (), {"item_id": item, "desfecho": m["desfecho"]})()], len(fila) - 1

    def obter(pid):
        return {"id": pid, "estado": "review" if m["editavel"] else "applied"}

    monkeypatch.setattr(cotacoes, "recorte_do_lote", recorte)
    monkeypatch.setattr(cotacoes, "pesquisar_em_lote", passo)
    monkeypatch.setattr(repo, "obter_pesquisa", obter)
    monkeypatch.setattr(vig, "itens_aguardando", lambda pid: list(m["pendentes"]))
    return m


def _executar(banco, cofre, auth, **kw):
    continuacoes = []
    kw.setdefault("dormir", lambda s: None)
    estado = coleta_worker.executar_coleta(
        job_id=JOB, token="token-do-aviso", tenant_id=kw.pop("tenant_id", TENANT_A),
        auth_user_id=USUARIO_A, secretaria_id=None, rest=banco.cliente(), cofre=cofre,
        auth=auth, continuar=lambda tok, espera=None: continuacoes.append(espera),
        dono=kw.pop("dono", "executor-1"), fontes=[], **kw)
    return estado, continuacoes


def _patches(banco):
    return [banco.corpo(c) for c in banco.chamadas if c.method == "PATCH"]


def _aberta(cofre, agora, **registro):
    """Uma vigília aberta no cofre, como o fim do lote a deixa."""
    base = vig.abrir(job_id=JOB, pesquisa_id=P, tenant_id=TENANT_A, auth_user_id=USUARIO_A,
                     agora=agora, limite_da_sessao=agora + 12 * 3600, aguardando=2)
    reg = {**base, **registro}
    vig.Vigia(cofre, JOB, agora=lambda: agora).guardar(reg)
    return reg


# ---------------------------------------------------------------------------
# Abertura no fim do lote
# ---------------------------------------------------------------------------
def _lote_automatico(banco, **extra):
    banco.responder("GET", "api_jobs", 200, [_linha(parametros={
        "modo": "automatico", "item_ids": ["i1", "i2", "i3"]}, **extra)])


def _passada_do_lote(monkeypatch, m):
    """A passada normal do lote: cada item uma vez, i2 e i3 ficam pendentes."""
    def passo(ctx, pesquisa_id, *, modo, tamanho, ja_tentados, item_ids=None, **opcoes):
        fila = [i for i in item_ids if i not in ja_tentados]
        if not fila:
            return [], 0
        ja_tentados.add(fila[0])
        desfecho = "pronto_para_revisao" if fila[0] == "i1" else "amostra_insuficiente"
        return [type("R", (), {"item_id": fila[0], "desfecho": desfecho})()], len(fila) - 1

    monkeypatch.setattr(cotacoes, "pesquisar_em_lote", passo)


def test_lote_automatico_com_pendente_abre_a_vigilia_e_mantem_a_sessao(banco, mundo, monkeypatch):
    _passada_do_lote(monkeypatch, mundo)
    _lote_automatico(banco)
    cofre, auth = _cofre_com_sessao(time.time() + 3600), AuthFalso()
    estado, continuacoes = _executar(banco, cofre, auth)
    assert estado == "succeeded"
    final = _patches(banco)[-1]
    assert final["estado"] == "succeeded"                     # a tela vê o lote concluído
    assert final["resultado"]["vigilia"]["fase"] == "aguardando"
    assert final["resultado"]["vigilia"]["aguardando"] == 2
    registro = cofre.ler_vigilia(JOB)
    assert registro["pesquisa_id"] == P and registro["tenant_id"] == TENANT_A
    assert continuacoes == [vig.BASE_S]                       # próxima conferência agendada
    assert auth.encerradas == [] and cofre.ler(JOB) is not None   # sessão segue
    assert not cofre.travado(JOB)


@pytest.mark.parametrize("caso", ["flag_desligada", "modo_manual", "sem_pendente"])
def test_sem_as_condicoes_o_lote_termina_como_antes(banco, mundo, monkeypatch, caso):
    _passada_do_lote(monkeypatch, mundo)
    if caso == "flag_desligada":
        mundo["flags"] = set()
    if caso == "sem_pendente":
        mundo["pendentes"] = []
    modo = "manual" if caso == "modo_manual" else "automatico"
    banco.responder("GET", "api_jobs", 200, [_linha(parametros={
        "modo": modo, "item_ids": ["i1", "i2", "i3"]})])
    cofre, auth = _cofre_com_sessao(time.time() + 3600), AuthFalso()
    estado, continuacoes = _executar(banco, cofre, auth)
    assert estado == "succeeded" and continuacoes == []
    assert "vigilia" not in _patches(banco)[-1]["resultado"]
    assert cofre.ler_vigilia(JOB) is None
    assert len(auth.encerradas) == 1 and cofre.ler(JOB) is None


def test_redis_fora_na_abertura_deixa_o_lote_como_sempre(banco, mundo, monkeypatch):
    _passada_do_lote(monkeypatch, mundo)
    _lote_automatico(banco)
    cofre, auth = _cofre_com_sessao(time.time() + 3600), AuthFalso()

    def fora(*a, **k):
        raise ConnectionError("redis fora")

    monkeypatch.setattr(cofre, "guardar_vigilia", fora)
    estado, continuacoes = _executar(banco, cofre, auth)
    assert estado == "succeeded" and continuacoes == []
    corpos = _patches(banco)
    assert corpos[-2]["estado"] == "succeeded"                 # o lote foi gravado antes
    assert corpos[-1]["resultado"]["vigilia"] == {
        **corpos[-1]["resultado"]["vigilia"], "fase": "encerrada", "fim": "sem_cofre"}
    assert len(auth.encerradas) == 1                           # sem vigília, sessão encerrada


# ---------------------------------------------------------------------------
# Conferência
# ---------------------------------------------------------------------------
def test_conferencia_busca_so_o_que_voltou_e_agenda_a_proxima(banco, mundo):
    agora = time.time()
    cofre, auth = _cofre_com_sessao(agora + 3600), AuthFalso()
    _aberta(cofre, agora - vig.BASE_S)
    mundo["novos"] = {"i2"}
    banco.responder("GET", "api_jobs", 200, [_linha(estado="succeeded")])
    estado, continuacoes = _executar(banco, cofre, auth)
    assert estado == "succeeded"
    assert mundo["buscas"] == ["i2"] and mundo["modo_do_recorte"] == "automatico"
    assert not any("estado" in c for c in _patches(banco))     # a vigília não mexe em estado
    registro = cofre.ler_vigilia(JOB)
    assert registro["rodadas"] == 1 and registro["melhoraram"] == 1
    assert continuacoes == [vig.BASE_S] and auth.encerradas == []
    espelho = _patches(banco)[-1]["resultado"]["vigilia"]
    assert espelho["fase"] == "aguardando" and espelho["rodadas"] == 1


def test_todos_atendidos_encerra_e_fecha_a_sessao(banco, mundo):
    agora = time.time()
    cofre, auth = _cofre_com_sessao(agora + 3600), AuthFalso()
    _aberta(cofre, agora - vig.BASE_S)
    banco.responder("GET", "api_jobs", 200, [_linha(estado="succeeded")])
    estado, continuacoes = _executar(banco, cofre, auth)
    assert sorted(mundo["buscas"]) == ["i2", "i3"] and continuacoes == []
    assert _patches(banco)[-1]["resultado"]["vigilia"]["fim"] == "atendidos"
    assert cofre.ler_vigilia(JOB) is None and len(auth.encerradas) == 1


def test_rodada_sem_melhora_dobra_a_espera(banco, mundo):
    agora = time.time()
    cofre, auth = _cofre_com_sessao(agora + 3600), AuthFalso()
    _aberta(cofre, agora - vig.BASE_S)
    mundo["novos"], mundo["desfecho"] = {"i2"}, "amostra_insuficiente"
    banco.responder("GET", "api_jobs", 200, [_linha(estado="succeeded")])
    _, continuacoes = _executar(banco, cofre, auth)
    assert continuacoes == [min(vig.MAXIMA_S, 2 * vig.BASE_S)]


def test_nada_novo_no_indice_nao_busca_nada_e_segue_esperando(banco, mundo):
    agora = time.time()
    cofre, auth = _cofre_com_sessao(agora + 3600), AuthFalso()
    _aberta(cofre, agora - vig.BASE_S)
    mundo["novos"] = set()
    banco.responder("GET", "api_jobs", 200, [_linha(estado="succeeded")])
    _, continuacoes = _executar(banco, cofre, auth)
    assert mundo["buscas"] == [] and continuacoes == [min(vig.MAXIMA_S, 2 * vig.BASE_S)]


# ---------------------------------------------------------------------------
# Duplicidade e concorrência
# ---------------------------------------------------------------------------
def test_aviso_adiantado_duplicado_sai_sem_tocar_em_nada(banco, mundo):
    agora = time.time()
    cofre, auth = _cofre_com_sessao(agora + 3600), AuthFalso()
    _aberta(cofre, agora)                                      # próxima daqui a BASE_S
    antes = cofre.ler_vigilia(JOB)
    banco.responder("GET", "api_jobs", 200, [_linha(estado="succeeded")])
    estado, continuacoes = _executar(banco, cofre, auth)
    assert estado == "succeeded" and continuacoes == [] and mundo["recortes"] == 0
    assert _patches(banco) == [] and cofre.ler_vigilia(JOB) == antes
    assert auth.encerradas == []                               # a cadeia certa segue


def test_dois_avisos_da_mesma_hora_fazem_uma_rodada_so(banco, mundo):
    agora = time.time()
    cofre, auth = _cofre_com_sessao(agora + 3600), AuthFalso()
    _aberta(cofre, agora - vig.BASE_S)
    banco.responder("GET", "api_jobs", 200, [_linha(estado="succeeded")])
    banco.responder("GET", "api_jobs", 200, [])                # sem lote mais novo
    banco.responder("GET", "api_jobs", 200, [])
    mundo["pendentes"] = ["i2", "i3", "i9"]                   # sobra pendente: não encerra
    _executar(banco, cofre, auth)
    banco.responder("GET", "api_jobs", 200, [_linha(estado="succeeded")])
    _, continuacoes = _executar(banco, cofre, auth, dono="executor-2")
    assert sorted(mundo["buscas"]) == ["i2", "i3"]             # cada item uma vez
    assert mundo["recortes"] == 1 and continuacoes == []


def test_dois_executores_ao_mesmo_tempo_um_sai_sem_tocar_em_nada(banco, mundo):
    agora = time.time()
    cofre, auth = _cofre_com_sessao(agora + 3600), AuthFalso()
    _aberta(cofre, agora - vig.BASE_S)
    assert cofre.travar(JOB, "outro-executor", 180)
    estado, continuacoes = _executar(banco, cofre, auth)
    assert estado == "ocupado" and banco.chamadas == [] and mundo["recortes"] == 0
    assert cofre.ler_vigilia(JOB) is not None and continuacoes == []


def test_lote_novo_da_pessoa_ganha_e_a_vigilia_para(banco, mundo):
    agora = time.time()
    cofre, auth = _cofre_com_sessao(agora + 3600), AuthFalso()
    _aberta(cofre, agora - vig.BASE_S)
    banco.responder("GET", "api_jobs", 200, [_linha(estado="succeeded")])
    banco.responder("GET", "api_jobs", 200, [{"id": OUTRO}])  # o mais novo é outro
    _, continuacoes = _executar(banco, cofre, auth)
    assert mundo["buscas"] == [] and continuacoes == []
    assert _patches(banco)[-1]["resultado"]["vigilia"]["fim"] == "lote_novo"
    assert cofre.ler_vigilia(JOB) is None and len(auth.encerradas) == 1


def test_lote_novo_no_meio_da_rodada_para_no_passo_seguinte(banco, mundo):
    agora = time.time()
    cofre, auth = _cofre_com_sessao(agora + 3600), AuthFalso()
    _aberta(cofre, agora - vig.BASE_S)
    banco.responder("GET", "api_jobs", 200, [_linha(estado="succeeded")])
    banco.responder("GET", "api_jobs", 200, [])                # na largada: nenhum
    banco.responder("GET", "api_jobs", 200, [{"id": OUTRO}])  # depois do 1º item: há
    _executar(banco, cofre, auth)
    assert mundo["buscas"] == ["i2"]                          # i3 fica para o lote novo
    assert _patches(banco)[-1]["resultado"]["vigilia"]["fim"] == "lote_novo"


def test_leitura_de_lote_recusada_na_duvida_a_vigilia_para(banco, mundo):
    agora = time.time()
    cofre, auth = _cofre_com_sessao(agora + 3600), AuthFalso()
    _aberta(cofre, agora - vig.BASE_S)
    banco.responder("GET", "api_jobs", 200, [_linha(estado="succeeded")])
    banco.responder("GET", "api_jobs", 400, {"message": "recusada"})
    _executar(banco, cofre, auth)
    assert mundo["buscas"] == [] and cofre.ler_vigilia(JOB) is None


def test_banco_fora_ao_ler_os_lotes_volta_a_fila_sem_buscar_nem_encerrar(banco, mundo):
    agora = time.time()
    cofre, auth = _cofre_com_sessao(agora + 3600), AuthFalso()
    registro = _aberta(cofre, agora - vig.BASE_S)
    banco.responder("GET", "api_jobs", 200, [_linha(estado="succeeded")])
    banco.responder("GET", "api_jobs", 503, {"message": "fora"})
    with pytest.raises(coleta_worker.Reenfileirar):
        _executar(banco, cofre, auth)
    assert mundo["buscas"] == [] and cofre.ler_vigilia(JOB) == registro
    assert auth.encerradas == []


# ---------------------------------------------------------------------------
# Adulteração: a linha do job é do cliente
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("adulterada", [
    {"recurso_id": OUTRO},                                     # aponta outra cotação
    {"auth_user_id": "88888888-0000-4000-8000-000000000009"},
    {"tenant_id": "99999999-0000-4000-8000-000000000009"},
])
def test_job_adulterado_encerra_sem_buscar_nem_gravar(banco, mundo, adulterada):
    agora = time.time()
    cofre, auth = _cofre_com_sessao(agora + 3600), AuthFalso()
    _aberta(cofre, agora - vig.BASE_S)
    banco.responder("GET", "api_jobs", 200, [_linha(estado="succeeded", **adulterada)])
    _, continuacoes = _executar(banco, cofre, auth)
    assert mundo["recortes"] == 0 and _patches(banco) == [] and continuacoes == []
    assert cofre.ler_vigilia(JOB) is None and len(auth.encerradas) == 1


def test_aviso_de_outro_tenant_nao_conduz_a_vigilia(banco, mundo):
    agora = time.time()
    cofre, auth = _cofre_com_sessao(agora + 3600), AuthFalso()
    _aberta(cofre, agora - vig.BASE_S)
    banco.responder("GET", "api_jobs", 200, [_linha(estado="succeeded")])
    _executar(banco, cofre, auth, tenant_id="99999999-0000-4000-8000-000000000009")
    assert mundo["recortes"] == 0 and cofre.ler_vigilia(JOB) is None


def test_espelho_adulterado_nao_adianta_nem_prolonga(banco, mundo):
    """O dono reescreve `resultado.vigilia` (próxima no passado, prazo em
    2099, 999 rodadas): quem decide é o cofre — o aviso segue adiantado."""
    agora = time.time()
    cofre, auth = _cofre_com_sessao(agora + 3600), AuthFalso()
    _aberta(cofre, agora)
    falso = {"vigilia": {"fase": "aguardando", "proxima": "2000-01-01T00:00:00+00:00",
                         "ate": "2099-01-01T00:00:00+00:00", "rodadas": 999}}
    banco.responder("GET", "api_jobs", 200, [_linha(estado="succeeded", resultado=falso)])
    _executar(banco, cofre, auth)
    assert mundo["recortes"] == 0 and _patches(banco) == []


def test_estado_do_job_reescrito_pelo_dono_nao_abre_lote_nem_estende(banco, mundo):
    """O dono põe o job de volta em `running`: com vigília no cofre, o aviso
    é uma conferência (com os mesmos limites), não uma passada nova."""
    agora = time.time()
    cofre, auth = _cofre_com_sessao(agora + 3600), AuthFalso()
    _aberta(cofre, agora - vig.BASE_S, ate=agora - 1)          # prazo do cofre vencido
    banco.responder("GET", "api_jobs", 200, [_linha(estado="running")])
    estado, continuacoes = _executar(banco, cofre, auth)
    assert estado == "running" and mundo["recortes"] == 0 and continuacoes == []
    assert not any("estado" in c for c in _patches(banco))
    assert cofre.ler_vigilia(JOB) is None and len(auth.encerradas) == 1


# ---------------------------------------------------------------------------
# Limites e rollback
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("caso,motivo", [
    ("prazo", "prazo"), ("rodadas", "rodadas"), ("flag", "desligada"),
    ("fechada", "cotacao_fechada"), ("conta", None)])
def test_limites_encerram_a_vigilia(banco, mundo, caso, motivo):
    agora = time.time()
    cofre, auth = _cofre_com_sessao(agora + 3600), AuthFalso()
    extra = {"ate": agora - 1} if caso == "prazo" else {}
    if caso == "rodadas":
        extra = {"rodadas": vig.RODADAS_MAX}
    _aberta(cofre, agora - vig.BASE_S, **extra)
    if caso == "flag":
        mundo["flags"] = set()                                 # o rollback: desligar a flag
    if caso == "fechada":
        mundo["editavel"] = False
    if caso == "conta":
        banco.usuarios = [{"id": "x", "ativo": False, "tenant_id": TENANT_A}]
    banco.responder("GET", "api_jobs", 200, [_linha(estado="succeeded")])
    _, continuacoes = _executar(banco, cofre, auth)
    assert mundo["buscas"] == [] and continuacoes == []
    assert cofre.ler_vigilia(JOB) is None and len(auth.encerradas) == 1
    fins = [c["resultado"]["vigilia"].get("fim") for c in _patches(banco)]
    assert fins == ([motivo] if motivo else [])               # conta revogada: nada gravado


def test_proxima_alem_do_prazo_encerra_em_vez_de_agendar(banco, mundo):
    agora = time.time()
    cofre, auth = _cofre_com_sessao(agora + 3600), AuthFalso()
    _aberta(cofre, agora - vig.BASE_S, ate=agora + 60)
    mundo["pendentes"], mundo["novos"] = ["i2", "i9"], {"i2"}
    banco.responder("GET", "api_jobs", 200, [_linha(estado="succeeded")])
    _, continuacoes = _executar(banco, cofre, auth)
    assert continuacoes == [] and cofre.ler_vigilia(JOB) is None


# ---------------------------------------------------------------------------
# Falhas no caminho: banco, sessão, fatia (retomada)
# ---------------------------------------------------------------------------
def test_banco_fora_na_rodada_volta_a_fila_sem_encerrar(banco, mundo):
    agora = time.time()
    cofre, auth = _cofre_com_sessao(agora + 3600), AuthFalso()
    registro = _aberta(cofre, agora - vig.BASE_S)
    mundo["erro"] = db.ErroBanco("conexão")
    banco.responder("GET", "api_jobs", 200, [_linha(estado="succeeded")])
    with pytest.raises(coleta_worker.Reenfileirar):
        _executar(banco, cofre, auth)
    assert cofre.ler_vigilia(JOB) == registro and auth.encerradas == []
    assert not any("estado" in c for c in _patches(banco))     # o job NÃO vira falha


def test_rodada_interrompida_pela_fatia_retoma_sem_perder_nem_repetir(banco, mundo):
    agora = time.time()
    cofre, auth = _cofre_com_sessao(agora + 3600), AuthFalso()
    _aberta(cofre, agora - vig.BASE_S)
    mundo["novos"] = {"i2", "i3", "i4"}
    mundo["pendentes"] = ["i2", "i3", "i4", "i9"]
    # a fatia acaba depois do 1º item buscado (o relógio anda com o trabalho,
    # não com o número de leituras)
    banco.responder("GET", "api_jobs", 200, [_linha(estado="succeeded")])
    _, continuacoes = _executar(banco, cofre, auth, fatia_s=40,
                                agora=lambda: agora + (50 if mundo["buscas"] else 0))
    feitas = list(mundo["buscas"])
    assert continuacoes == [vig.CONTINUAR_RODADA_S] and feitas == ["i2"]
    assert cofre.ler_vigilia(JOB)["rodadas"] == 0              # rodada ainda aberta
    # o aviso seguinte (15 s depois) recomputa o recorte e termina a rodada
    banco.responder("GET", "api_jobs", 200, [_linha(estado="succeeded")])
    _executar(banco, cofre, auth, agora=lambda: agora + 60)
    assert sorted(mundo["buscas"]) == ["i2", "i3", "i4"]       # nenhum perdido, nenhum 2×
    assert cofre.ler_vigilia(JOB)["rodadas"] == 1


def test_sessao_vencida_na_rodada_encerra_sem_marcar_falha(banco, mundo, monkeypatch):
    from govconect_api.sessao_lote import SessaoEncerrada

    agora = time.time()
    cofre, auth = _cofre_com_sessao(agora + 3600), AuthFalso()
    _aberta(cofre, agora - vig.BASE_S)
    mundo["erro"] = SessaoEncerrada("prazo máximo da sessão do lote")
    banco.responder("GET", "api_jobs", 200, [_linha(estado="succeeded")])
    estado, continuacoes = _executar(banco, cofre, auth)
    assert estado == "succeeded" and continuacoes == []
    assert not any(c.get("erro_codigo") for c in _patches(banco))
    assert cofre.ler_vigilia(JOB) is None


# ---------------------------------------------------------------------------
# Reinício do worker e perda do Redis
# ---------------------------------------------------------------------------
def _zelar(banco, cofre, auth, agora):
    devolvidos = []
    coleta_worker.zelar(cofre=cofre, auth=auth, rest=banco.cliente(),
                        reenfileirar=lambda job, tok: devolvidos.append(job["id"]),
                        agora=lambda: agora)
    return devolvidos


def test_zelador_nao_encerra_a_sessao_de_lote_concluido_em_vigilia(banco):
    """Regressão: o zelador encerrava a sessão de todo job terminado — a
    vigília morreria na primeira passada dele."""
    agora = time.time()
    cofre, auth = _cofre_com_sessao(agora + 3600), AuthFalso()
    _aberta(cofre, agora)
    banco.responder("GET", "api_jobs", 200, [_linha(estado="succeeded")])
    assert _zelar(banco, cofre, auth, agora + 60) == []
    assert auth.encerradas == [] and cofre.ler(JOB) is not None


def test_worker_reiniciado_na_espera_o_zelador_devolve_o_aviso_uma_vez(banco, mundo):
    agora = time.time()
    cofre, auth = _cofre_com_sessao(agora + 3600), AuthFalso()
    registro = _aberta(cofre, agora - vig.BASE_S)
    depois = registro["proxima"] + coleta_worker.PARADO_S + 1   # o aviso agendado se perdeu
    for _ in range(2):
        banco.responder("GET", "api_jobs", 200, [_linha(estado="succeeded")])
    assert _zelar(banco, cofre, auth, depois) == [JOB]
    assert _zelar(banco, cofre, auth, depois + 60) == []       # não empilha avisos
    # o aviso devolvido conduz UMA rodada
    banco.responder("GET", "api_jobs", 200, [_linha(estado="succeeded")])
    _executar(banco, cofre, auth)
    assert sorted(mundo["buscas"]) == ["i2", "i3"]


def test_redis_perdido_nada_e_gravado_e_a_api_diz_interrompida(banco, mundo, caplog):
    """Perda do Redis = sessão própria e vigília somem juntas. O aviso que
    sobrar não encontra registro: o job concluído não é tocado. A API vê o
    espelho órfão e diz `interrompida` — DETECÇÃO, não retomada."""
    agora = time.time()
    cofre_perdido, auth = CofreMemoria(), AuthFalso()          # Redis reiniciado: vazio
    espelho = {"vigilia": vig.espelho(vig.abrir(
        job_id=JOB, pesquisa_id=P, tenant_id=TENANT_A, auth_user_id=USUARIO_A, agora=agora,
        limite_da_sessao=agora + 12 * 3600, aguardando=2), vig.AGUARDANDO)}
    banco.responder("GET", "api_jobs", 200, [_linha(estado="succeeded", resultado=espelho)])
    estado, continuacoes = _executar(banco, cofre_perdido, auth)
    assert estado == "succeeded" and continuacoes == [] and mundo["recortes"] == 0
    assert _patches(banco) == []

    from fastapi.testclient import TestClient

    from apoio_jwt import Emissor
    from test_coleta import _api, _h, FilaFalsa

    emissor = Emissor()
    api = _api(emissor, banco, FilaFalsa())
    api.app.state.cofre_lote = cofre_perdido
    banco.responder("GET", "api_jobs", 200, [_linha(estado="succeeded", resultado=espelho)])
    with caplog.at_level("WARNING"):
        r = api.get(f"/api/v1/jobs/{JOB}", headers=_h(emissor))
    assert r.status_code == 200
    assert r.json()["resultado"]["vigilia"]["fase"] == "interrompida"
    assert any("vigilia_interrompida" in m for m in caplog.messages)
    assert isinstance(api, TestClient)


def test_api_com_registro_no_cofre_mantem_aguardando(banco):
    from apoio_jwt import Emissor
    from test_coleta import _api, _h, FilaFalsa

    agora = time.time()
    cofre = CofreMemoria()
    registro = _aberta(cofre, agora)
    espelho = {"vigilia": vig.espelho(registro, vig.AGUARDANDO)}
    emissor = Emissor()
    api = _api(emissor, banco, FilaFalsa())
    api.app.state.cofre_lote = cofre
    banco.responder("GET", "api_jobs", 200, [_linha(estado="succeeded", resultado=espelho)])
    r = api.get(f"/api/v1/jobs/{JOB}", headers=_h(emissor))
    assert r.json()["resultado"]["vigilia"]["fase"] == "aguardando"


def test_pedir_cotacao_automatica_durante_a_vigilia_cria_lote_novo(banco, mundo):
    """O lote em vigília está `succeeded`: não segura o botão (`lote_vivo`),
    e a pessoa tem o lote dela na hora; a vigília cede no próximo aviso."""
    linha = _linha(estado="succeeded", parametros={"modo": "automatico", "sessao_propria": True},
                   atualizado_em=time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()))
    assert not coleta.lote_vivo(linha, time.time())
