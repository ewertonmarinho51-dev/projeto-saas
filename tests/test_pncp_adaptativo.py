"""
Controle adaptativo do importador (03/12/2026) e conexão HTTP persistente.

Produção, v6 com 16 executores num VPS de 1 vCPU: o regulador ia de 16 a 1
executor e voltava a cada minuto (carga média 2,4/CPU). O profiling mostrou
que a CPU era quase toda do TLS (40,6 ms por chamada com conexão nova contra
0,32 ms para transformar, validar e serializar um preço). Estas provas fixam:
a conexão é reaproveitada; a concorrência desce e sobe aos poucos, com média
móvel, histerese e intervalo mínimo; o nível que rende mais preços novos por
hora é achado sozinho; a taxa de cada fonte se ajusta à parte; o crítico
continua pausando na hora.
"""
from __future__ import annotations

import http.server
import json
import socket
import threading
from datetime import datetime, timezone

import pytest

from src.precos import pncp_indice
from src.precos import pncp_integral as pi


# ---------------------------------------------------------------------------
# Conexão persistente
# ---------------------------------------------------------------------------
class _Servidor(http.server.ThreadingHTTPServer):
    daemon_threads = True


def _servidor(rotas, fechar_sem_avisar=False):
    conexoes = []

    class Tratador(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def setup(self):
            super().setup()
            conexoes.append(self.client_address)

        def log_message(self, *a):
            pass

        def do_GET(self):  # noqa: N802
            status, cab, corpo = rotas(self.path)
            self.send_response(status)
            for k, v in cab.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)
            if fechar_sem_avisar:
                # keep-alive vencido do lado do servidor: fecha sem avisar
                self.close_connection = True

    srv = _Servidor(("127.0.0.1", 0), Tratador)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, conexoes


@pytest.fixture(autouse=True)
def _sem_conexoes_herdadas():
    pi._CONEXOES.pool = {}
    yield
    for conexao in (getattr(pi._CONEXOES, "pool", None) or {}).values():
        conexao.close()
    pi._CONEXOES.pool = {}


def test_chamadas_seguidas_reaproveitam_a_mesma_conexao():
    srv, conexoes = _servidor(lambda caminho: (200, {}, json.dumps({"p": caminho}).encode()))
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        abertas = pi.ABERTURAS_DE_CONEXAO[0]
        for i in range(5):
            status, _, corpo = pi._abrir(f"{base}/x?pagina={i}")
            assert status == 200 and json.loads(corpo) == {"p": f"/x?pagina={i}"}
        assert len(conexoes) == 1
        assert pi.ABERTURAS_DE_CONEXAO[0] - abertas == 1
    finally:
        srv.shutdown()


def test_servidor_que_fecha_a_conexao_nao_vira_falha():
    srv, conexoes = _servidor(lambda caminho: (200, {"Connection": "close"}, b"{}"))
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        for _ in range(3):
            assert pi._abrir(f"{base}/y")[0] == 200
        assert len(conexoes) == 3          # cada resposta pediu fechar: reabre
    finally:
        srv.shutdown()


def test_conexao_viva_que_o_servidor_derrubou_e_refeita_uma_vez():
    srv, conexoes = _servidor(lambda caminho: (200, {}, b"{}"), fechar_sem_avisar=True)
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        for _ in range(3):
            assert pi._abrir(f"{base}/z")[0] == 200
        assert len(conexoes) == 3            # cada uma refeita, nenhuma virou falha
    finally:
        srv.shutdown()


def test_redirecionamento_e_seguido_e_codigos_de_erro_chegam_com_cabecalho():
    def rotas(caminho):
        if caminho == "/velho":
            return 301, {"Location": "/novo"}, b""
        if caminho == "/novo":
            return 200, {}, b'{"ok": 1}'
        return 429, {"Retry-After": "7"}, b""
    srv, _ = _servidor(rotas)
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        assert pi._abrir(f"{base}/velho")[2] == b'{"ok": 1}'
        status, cab, _ = pi._abrir(f"{base}/limite")
        assert status == 429 and pi._retry_after(cab) == 7.0
    finally:
        srv.shutdown()


def test_porta_fechada_e_falha_transitoria():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        porta = s.getsockname()[1]
    with pytest.raises(pi.FalhaTransitoria, match="rede"):
        pi._abrir(f"http://127.0.0.1:{porta}/x", timeout=2)


def test_um_contexto_tls_por_processo():
    assert pi._contexto_tls() is pi._contexto_tls()


# ---------------------------------------------------------------------------
# Concorrência adaptativa
# ---------------------------------------------------------------------------
def _passos(a, teto, cpu_de, vazao_de, segundos, *, passo=30.0, pressao_de=None):
    """Simula o controle: a cada `passo` s, amostra a CPU que o nível produz
    e acumula os preços novos que ele rende. Devolve o histórico de níveis."""
    agora, incorporadas, niveis = 0.0, 0.0, []
    a.ajustar(agora, teto, 0)
    while agora < segundos:
        agora += passo
        incorporadas += vazao_de(a.nivel) * passo / 3600
        a.amostrar(cpu_de(a.nivel))
        a.ajustar(agora, teto, int(incorporadas),
                  pressao=bool(pressao_de and pressao_de(agora)))
        niveis.append(a.nivel)
    return niveis


def _viradas(niveis):
    """Quantas vezes o sentido do ajuste mudou (sobe→desce ou desce→sobe)."""
    deltas = [b - a for a, b in zip(niveis, niveis[1:]) if b != a]
    return sum(1 for x, y in zip(deltas, deltas[1:]) if (x > 0) != (y > 0))


def test_comeca_na_metade_do_teto():
    a = pi.Adaptativo()
    assert a.ajustar(0.0, 16, 0) == "inicio 8" and a.nivel == 8


def test_cpu_alta_desce_aos_poucos_nunca_direto_a_um():
    a = pi.Adaptativo(nivel=16, _ajustado_em=0.0, _janela=(0.0, 0))
    a.amostrar(0.99)
    assert a.ajustar(100.0, 16, 0) == "cpu 0.99 16->12"
    assert a.nivel == 12
    # intervalo mínimo: outra descida só depois de `descer_apos_s`
    assert a.ajustar(150.0, 16, 0) is None and a.nivel == 12
    assert a.ajustar(191.0, 16, 0) is not None and a.nivel == 9


def test_uma_amostra_alta_isolada_nao_derruba():
    a = pi.Adaptativo(nivel=8, _ajustado_em=0.0, _janela=(0.0, 0))
    for _ in range(5):
        a.amostrar(0.5)
    a.amostrar(1.0)                       # pico de uma amostra
    assert a.cpu_media < a.cpu_alto
    assert a.ajustar(400.0, 16, 100) != "cpu" and a.nivel >= 8


def test_zona_morta_mantem_o_nivel():
    a = pi.Adaptativo()
    niveis = _passos(a, 16, cpu_de=lambda n: 0.78, vazao_de=lambda n: 1000 * n,
                     segundos=3 * 3600)
    assert set(niveis) == {8}             # entre 70% e 85%: não mexe


def test_folga_sobe_de_um_em_um_no_intervalo_da_janela():
    a = pi.Adaptativo()
    niveis = _passos(a, 16, cpu_de=lambda n: 0.3, vazao_de=lambda n: 1000 * n,
                     segundos=1200)
    assert niveis[0] == 8 and max(niveis) <= 12
    assert all(b - a_ in (0, 1) for a_, b in zip(niveis, niveis[1:]))


def test_converge_sem_oscilar_onde_a_cpu_satura():
    """A planta de produção: 1 vCPU, cada executor ~8% de CPU, a vazão
    cresce com o nível. O regulador antigo ia 16 → 1 → 16 a cada minuto."""
    a = pi.Adaptativo()
    niveis = _passos(a, 16, cpu_de=lambda n: min(1.0, 0.08 * n + 0.05),
                     vazao_de=lambda n: 2500 * n, segundos=4 * 3600)
    ultima_hora = niveis[-120:]
    assert max(ultima_hora) - min(ultima_hora) <= 1     # estável na última hora
    assert 8 <= min(ultima_hora) and max(ultima_hora) <= 10   # CPU entre 69% e 85%
    assert _viradas(niveis) <= 4
    assert 1 not in niveis


def test_acha_o_nivel_de_maior_vazao_quando_a_fonte_e_o_limite():
    """CPU com folga, mas acima de 10 executores a fonte devolve menos (429,
    fila): o controle não sobe ao teto; fica no nível que rende mais."""
    a = pi.Adaptativo(nivel=6, explorar_s=3600)

    def vazao(n):
        return 3000 * n if n <= 10 else 30000 - 4000 * (n - 10)
    niveis = _passos(a, 32, cpu_de=lambda n: 0.4, vazao_de=vazao, segundos=4 * 3600)
    assert a.melhor() == 10
    assert max(niveis) <= 11
    ultima_hora = niveis[-120:]
    assert sum(n == 10 for n in ultima_hora) >= 100


def test_pressao_do_banco_desce_gradual_e_volta_a_subir_sem_ela():
    a = pi.Adaptativo(nivel=12, explorar_s=600)
    niveis = _passos(a, 16, cpu_de=lambda n: 0.5, vazao_de=lambda n: 1000 * n,
                     segundos=2 * 3600, pressao_de=lambda t: 600 <= t < 1200)
    no_aperto = niveis[20:40]
    assert min(no_aperto) >= 1 and min(no_aperto) < 12
    passos = [b - a_ for a_, b in zip(niveis, niveis[1:]) if b != a_]
    assert all(p >= -4 for p in passos)                  # nenhum tombo de 12 a 1
    assert niveis[-1] > min(no_aperto)                   # voltou a subir


def test_aperto_do_banco_nao_trava_em_um_executor():
    """Produção, 04/12/2026: um aperto de 10 min no banco levou a pista de 4
    a 1 e o platô, gravado no nível NOVO, a prendeu em 1 por 30 min com a
    CPU a 10% — o nível 4 rendia 40 mil/h. Com o padrão (explorar_s=1800),
    acabado o aperto, volta ao nível que rendia mais em poucos minutos."""
    a = pi.Adaptativo(nivel=4)

    def vazao(n):
        return 10000 * n if n <= 4 else 40000 - 3000 * (n - 4)
    niveis = _passos(a, 16, cpu_de=lambda n: 0.1, vazao_de=vazao, segundos=4 * 3600,
                     pressao_de=lambda t: 7200 <= t < 7800)
    assert a.melhor() == 4
    no_aperto = niveis[int(7200 / 30):int(7800 / 30)]
    assert min(no_aperto) == 1
    # 10 min depois do fim do aperto já está de volta ao melhor nível
    depois = niveis[int(8400 / 30):int(9000 / 30)]
    assert min(depois) >= 4, depois
    assert max(niveis[int(7800 / 30):]) <= 5     # e não dispara acima dele


def test_cpu_alta_bloqueia_so_o_nivel_que_estourou():
    a = pi.Adaptativo(nivel=8, _ajustado_em=0.0, _janela=(0.0, 0))
    a.amostrar(0.99)
    assert a.ajustar(100.0, 16, 0) == "cpu 0.99 8->6"
    assert a._plato[0] == 7                     # 6 e 7 ainda podem; 8 não


def test_pausa_critica_recomeca_da_metade():
    a = pi.Adaptativo(nivel=12, _ajustado_em=0.0, _janela=(0.0, 0))
    assert a.ajustar(10.0, 16, 0, pausa=True) == "pausa 12->6"


def test_teto_do_operador_vale_na_hora():
    a = pi.Adaptativo(nivel=12, _ajustado_em=0.0, _janela=(0.0, 0))
    assert a.ajustar(1.0, 6, 0) == "teto 12->6"


# ---------------------------------------------------------------------------
# Taxa adaptativa, por fonte, separada da concorrência
# ---------------------------------------------------------------------------
def test_429_desce_a_taxa_da_fonte_aos_poucos_e_volta_sem_ele():
    r = pi.RitmoAdaptativo()
    assert r.ajustar("pncp.gov.br", 0.0, 3) is not None and r.fator("pncp.gov.br") == 0.7
    assert r.ajustar("pncp.gov.br", 30.0, 3) is None          # intervalo mínimo
    r.ajustar("pncp.gov.br", 61.0, 3)
    assert r.fator("pncp.gov.br") == pytest.approx(0.49)
    assert r.fator("dadosabertos.compras.gov.br") == 1.0      # a outra fonte não
    assert r.ajustar("pncp.gov.br", 100.0, 0) is None         # sobe só depois de 120 s
    r.ajustar("pncp.gov.br", 182.0, 0)
    assert r.fator("pncp.gov.br") == pytest.approx(0.59)


# ---------------------------------------------------------------------------
# Regulador com o adaptativo
# ---------------------------------------------------------------------------
def _reg(fila=None, cpu=None, **kw):
    relogio = [0.0]
    agora = datetime(2026, 12, 3, 15, 0, tzinfo=timezone.utc)
    incorporadas = [0]
    reg = pi.Regulador(fila or pi.FilaEmMemoria(), concorrencia=16, reavaliar_s=30,
                       relogio=lambda: relogio[0], agora=lambda: agora,
                       adaptativo=pi.Adaptativo(), ritmo=pi.RitmoAdaptativo(),
                       cpu=cpu, incorporadas=lambda: incorporadas[0], **kw)
    return reg, relogio, incorporadas


def test_gravacao_lenta_desce_um_passo_e_nao_corta_o_ritmo():
    reg, relogio, _ = _reg()
    assert reg.executores() == 8
    relogio[0] += 100
    reg.registrar_gravacao(9.0)
    assert reg.modo() == pi.MODO_BANCO_LENTO
    assert reg.executores() == 6                    # 8 → 6, não 1
    assert reg.fator_de_ritmo("pncp.gov.br") == 1.0  # a taxa não leva 0,3


def test_rajada_de_429_desce_a_taxa_e_nao_a_concorrencia():
    reg, relogio, _ = _reg()
    reg.modo()
    for _ in range(6):
        reg.registrar_http("429", "pncp.gov.br")
    relogio[0] += 31
    assert reg.executores("pncp.gov.br") == 8
    assert reg.fator_de_ritmo("pncp.gov.br") == pytest.approx(0.7)
    assert reg.fator_de_ritmo("dadosabertos.compras.gov.br") == 1.0


def test_cotacao_viva_continua_com_um_executor():
    fila = pi.FilaEmMemoria()
    fila.ajustar_controle(cotacoes_ativas=1)
    reg, _, _ = _reg(fila)
    assert reg.executores() == 1 and reg.fator_de_ritmo() < 1


@pytest.mark.parametrize("sinal", [
    pi.sinal_carga_do_host(limite_por_cpu=4.0, carga=lambda: 5.0, cpus=lambda: 1,
                           nivel=pi.PAUSA),
    pi.sinal_memoria_do_host(minimo_livre=0.03, livre=lambda: 0.02, nivel=pi.PAUSA),
])
def test_saturacao_grave_pausa_na_hora(sinal):
    reg, _, _ = _reg(sinais=[sinal])
    assert reg.modo() == pi.MODO_PAUSA and reg.executores() == 0
    assert reg.fator_de_ritmo() == 0.0


def test_banco_sem_resposta_continua_pausando():
    class Quebrada(pi.FilaEmMemoria):
        def cotacoes_ativas(self):
            raise RuntimeError("Connection terminated")
    reg, _, _ = _reg(Quebrada())
    assert reg.executores() == 0


def test_cpu_do_regulador_vem_da_media_movel():
    leituras = iter([0.95] * 50)
    reg, relogio, _ = _reg(cpu=lambda: next(leituras))
    reg.modo()
    for _ in range(6):
        relogio[0] += 31
        reg.modo()
    assert reg.estado()["cpu_media"] > 0.85
    assert 1 < reg.executores() < 8


def test_cpu_do_host_pelo_proc_stat():
    amostras = iter([(100, 1000), (130, 1100), (230, 1200)])
    medir = pi.cpu_do_host(lambda: next(amostras))
    assert medir() is None                              # a 1ª só guarda a base
    assert medir() == pytest.approx(0.7)                # 30 ocioso de 100
    assert medir() == pytest.approx(0.0)                # 100 ocioso de 100


def test_gravar_conta_so_os_precos_novos():
    antes = pi.INCORPORADAS[0]
    armazem = pncp_indice.ArmazemEmMemoria()
    linha = {"id_externo": "a#1#1", "numero_controle": "a", "hash_linha": "h"}
    pi.gravar(armazem, [linha], pi.Totais())
    pi.gravar(armazem, [linha], pi.Totais())            # a mesma de novo
    assert pi.INCORPORADAS[0] - antes == 1


# ---------------------------------------------------------------------------
# Capacidade do banco: aviso antes da pausa; limite autorizado sem volta aos 8
# ---------------------------------------------------------------------------
GB = 2**30


def test_alerta_avisa_cada_faixa_uma_vez(monkeypatch):
    eventos = []
    monkeypatch.setattr(pi, "_log", eventos.append)
    alerta = pi.AlertaCapacidade(limite_gb=24)
    assert alerta.observar(0, int(14.0 * GB)) is None          # 58%
    assert alerta.observar(60, int(14.5 * GB))["motivo"] == "faixa 60%"
    assert alerta.observar(120, int(14.6 * GB)) is None         # mesma faixa
    assert alerta.observar(180, int(17.0 * GB))["motivo"] == "faixa 70%"
    assert [e["evento"] for e in eventos] == ["alerta_capacidade"] * 2


def test_alerta_projeta_as_horas_ate_a_pausa():
    alerta = pi.AlertaCapacidade(limite_gb=24, faixas=())
    alerta.observar(0, int(10.0 * GB))
    evento = alerta.observar(3600, int(11.0 * GB))              # 1 GB/h
    assert evento["crescimento_gb_h"] == pytest.approx(1.0)
    assert evento["horas_ate_pausa"] == pytest.approx(9.4)     # 20,4 - 11
    assert evento["pausa_em_gb"] == pytest.approx(20.4)
    assert alerta.observar(3700, int(11.01 * GB)) is None       # não repete logo


def test_alerta_sem_pressa_nao_avisa():
    alerta = pi.AlertaCapacidade(limite_gb=24, faixas=())
    alerta.observar(0, int(6.0 * GB))
    assert alerta.observar(3600, int(6.07 * GB)) is None        # ~200 h até a pausa


def test_alerta_nunca_muda_o_modo():
    fila = pi.FilaEmMemoria()
    fila.ajustar_controle(saude={"conexoes": 1, "max_conexoes": 60,
                                 "banco_bytes": int(19 * GB), "consultas_longas": 0,
                                 "esperando_bloqueio": 0})
    alerta = pi.AlertaCapacidade(limite_gb=24)
    sinal = pi.sinal_saude_do_banco(fila, limite_disco_gb=24, alerta=alerta,
                                    relogio=lambda: 0.0)
    assert sinal() is None and 0.7 in alerta._avisadas          # avisou, não pausou


def test_limite_de_disco_padrao_e_o_autorizado_nao_os_8_do_plano(monkeypatch):
    monkeypatch.delenv("GOVCONECT_DB_DISCO_LIMITE_GB", raising=False)
    assert pi.LIMITE_DISCO_PADRAO_GB == 90                      # 19/12/2026
    fila = pi.FilaEmMemoria()
    fila.ajustar_controle(saude={"banco_bytes": int(6.9 * GB)})
    sinal = pi.sinal_saude_do_banco(fila, limite_disco_gb=pi.LIMITE_DISCO_PADRAO_GB)
    assert sinal() is None                                      # 6,9 GB não pausa
    fila.ajustar_controle(saude={"banco_bytes": int(20.5 * GB)})
    assert sinal() is None                                      # 20,5 GB não pausa mais
    fila.ajustar_controle(saude={"banco_bytes": int(76.4 * GB)})
    assert sinal() is None                                      # logo abaixo de 76,5
    fila.ajustar_controle(saude={"banco_bytes": int(76.6 * GB)})
    assert sinal()[0] == pi.PAUSA                               # 85% de 90 pausa


def test_script_de_implantacao_passa_o_limite_autorizado():
    from pathlib import Path
    script = (Path(__file__).resolve().parents[1] / "implantacao" / "importador_pncp.sh"
              ).read_text(encoding="utf-8")
    assert 'LIMITE_DISCO_GB="${LIMITE_DISCO_GB:-90}"' in script
    assert '--limite-disco-gb "$LIMITE_DISCO_GB"' in script
