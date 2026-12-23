"""
Busca pela medida no índice do PNCP (flag `precos_busca_por_medida`).

O índice recebia "260MMX360MM" como palavra única e perdia "Nº 10" e
"24/10": trazia envelope de todo tamanho e a barreira de atributo recusava
quase tudo (amostra insuficiente / similaridade). Medido no índice de
produção em 22/12/2026: envelope 260X360 7 → 50 linhas com a medida; fita
12X40 0 → 50; grampo 24/10 0 → 50.
"""
from __future__ import annotations

from datetime import date

import pytest

from src import db, governanca
from src.precos import cotacoes, pncp_indice
from src.precos.fontes import Consulta
from src.precos.pncp_indice import (PNCPIndice, chaves_de_casamento,
                                    grupo_da_medida, grupos_da_consulta,
                                    medidas, termos_da_retentativa)


@pytest.mark.parametrize("texto, esperado", [
    ("ENVELOPE BRANCO 260MMX360MM", [("260", "260"), ("360", "360")]),
    ("QUADRO 100 X 80 CM", [("100", "100"), ("80", "80")]),
    ("FITA DUPLA FACE 19MM X 1,5M", [("19", "19"), ("1.5", "1.5")]),
    ("ESPIRAL 33MM", [("33mm", "33")]),            # colada: como o índice guarda
    ("COLA P/ E.V.A 90 GR", [("90", "90")]),       # separada: o número
    ("COLCHETE BAILARINA Nº 10", [("10", "10")]),  # "Nº" vira "No" no NFKD
    ("COLCHETE N° 10", [("10", "10")]),
    ("PINCEL N. 02", [("02", "02")]),
    ("GRAMPO 24/10 CX COM 5000", [("24/10", "24/10")]),
    ("PAPEL 75G/M2", []),                          # gramatura não é medida do item
    ("CANETA AZUL NOVA 10 UN", []),                # "NOVA" não é "Nº"
    ("PASTA L", []),
])
def test_medidas_do_texto(texto, esperado):
    assert medidas(texto) == esperado


def test_grupo_e_o_nome_mais_a_medida_do_titulo():
    assert grupo_da_medida("ENVELOPE BRANCO 260MMX360MM ESPECIFICAÇÃO:") == \
        ["envelope", "branco", "260", "360"]
    assert grupo_da_medida("GRAMPO PARA GRAMPEADOR 24/10 CX COM 5000 "
                           "ESPECIFICAÇÃO:") == ["grampo", "grampeador", "24/10"]
    # a medida do caderno de especificação não conta: só a do título
    assert grupo_da_medida("PAPEL SULFITE A4 ESPECIFICAÇÃO: branco, "
                           "210 x 297 mm") == []
    assert grupo_da_medida("PASTA L ESPECIFICAÇÃO: transparente") == []
    assert grupo_da_medida("260X360") == []        # sem nome: número solto


def test_sem_a_flag_os_grupos_sao_os_de_antes():
    consulta = Consulta(descricao="ENVELOPE BRANCO 260MMX360MM",
                        termos_alternativos=("envelope saco",))
    assert grupos_da_consulta(consulta) == [
        ["260mmx360mm", "envelope", "branco"], ["envelope", "saco"]]
    assert grupos_da_consulta(consulta, por_medida=True) == [
        ["260mmx360mm", "envelope", "branco"],
        ["envelope", "branco", "260", "360"],
        ["envelope", "saco"]]


def test_o_grupo_novo_nao_passa_do_teto_de_grupos():
    variantes = tuple(f"envelope variante{i}" for i in range(8))
    grupos = grupos_da_consulta(
        Consulta(descricao="ENVELOPE BRANCO 260X360",
                 termos_alternativos=variantes), por_medida=True)
    assert len(grupos) == pncp_indice.MAX_GRUPOS
    assert grupos[1] == ["envelope", "branco", "260", "360"]


def test_casamento_normaliza_a_medida():
    assert {"260", "360", "ENVELOPE"} <= chaves_de_casamento(
        "Envelope saco 260 x 360 mm kraft")
    assert "33" in chaves_de_casamento("espiral 33 MM")
    assert "2" in chaves_de_casamento("Colchete nº 02 cx 72")


def test_retentativa_guarda_o_nome_e_a_medida():
    descricao = ("FITA ADESIVA 12X40. ESPECIFICAÇÃO: transparente, resistente, "
                 "plástico uniforme, adesivo, filme")
    termos = ["transparente", "resistente", "plastico", "uniforme", "adesiva",
              "adesivo", "12x40", "filme", "fita"]
    assert termos_da_retentativa(termos, descricao, 6) == [
        "fita", "adesiva", "12x40", "transparente", "resistente", "plastico"]


# ---------------------------------------------------------------------------
# A fonte
# ---------------------------------------------------------------------------
def _linha(ident: str, descricao: str) -> dict:
    return {"id_externo": ident, "descricao": descricao, "vigente": True}


ENVELOPES = {
    ("260mmx360mm", "envelope", "branco"): [
        _linha("a", "ENVELOPE BRANCO 229 X 324 MM"),
        _linha("b", "ENVELOPE BRANCO 260X360MM")],
    ("envelope", "branco", "260", "360"): [
        _linha("b", "ENVELOPE BRANCO 260X360MM"),
        _linha("c", "ENVELOPE 260X360MM KRAFT"),
        _linha("d", "Pasta 260 x 360")],
}


def _fonte(por_medida: bool, chamadas: list, linhas=ENVELOPES, falha=None):
    def buscar(termos, **_kw):
        chamadas.append(list(termos))
        if falha and falha(termos):
            raise RuntimeError("57014 canceling statement due to statement timeout")
        return list(linhas.get(tuple(termos), []))
    return PNCPIndice(buscar, por_medida=por_medida)


def _casadas(fonte, descricao):
    from src.precos import pncp_indice as mod

    vistas = []
    original = mod.referencia_da_linha
    mod.referencia_da_linha = lambda linha: vistas.append(linha["id_externo"]) or None
    try:
        fonte.pesquisar(Consulta(descricao=descricao,
                                 data_inicial=date(2026, 1, 1),
                                 data_final=date(2026, 12, 22), limite=50))
    finally:
        mod.referencia_da_linha = original
    return sorted(vistas)


def test_sem_a_flag_a_fonte_consulta_so_o_de_antes():
    chamadas = []
    vistas = _casadas(_fonte(False, chamadas), "ENVELOPE BRANCO 260MMX360MM")
    assert chamadas == [["260mmx360mm", "envelope", "branco"]]
    assert vistas == ["a", "b"]


def test_com_a_flag_entra_o_envelope_da_medida():
    chamadas = []
    vistas = _casadas(_fonte(True, chamadas), "ENVELOPE BRANCO 260MMX360MM")
    assert chamadas[1] == ["envelope", "branco", "260", "360"]
    # "c" só casa com a medida normalizada; "d" (pasta) tem 2 de 4 termos —
    # o filtro grosseiro deixa passar e a barreira de atributo decide depois
    assert vistas == ["a", "b", "c", "d"]


def test_retentativa_com_a_flag_busca_pelo_nome():
    descricao = ("FITA ADESIVA 12X40. ESPECIFICAÇÃO: transparente, resistente, "
                 "plástico uniforme, adesivo, filme")
    longo = lambda termos: len(termos) > 6   # noqa: E731
    for flag, primeira in ((False, "transparente"), (True, "fita")):
        chamadas = []
        _casadas(_fonte(flag, chamadas, linhas={}, falha=longo), descricao)
        assert chamadas[1][0] == primeira, (flag, chamadas)


def test_a_flag_chega_a_fonte_pela_montagem(monkeypatch):
    ligadas = {governanca.FLAG_PNCP_INDICE}
    monkeypatch.setattr(db, "flag_ativa", lambda nome: nome in ligadas)
    [indice] = [f for f in cotacoes._fontes_padrao() if isinstance(f, PNCPIndice)]
    assert indice._por_medida is False
    ligadas.add(governanca.FLAG_BUSCA_POR_MEDIDA)
    [indice] = [f for f in cotacoes._fontes_padrao() if isinstance(f, PNCPIndice)]
    assert indice._por_medida is True


def test_a_sonda_de_novidade_olha_os_mesmos_grupos_da_fonte(monkeypatch):
    """Codex no #274: sem isso, preço novo que só casa pela medida era 'não'."""
    from src.precos import repositorio as repo
    from src.precos import sonda

    vistos = []
    monkeypatch.setattr(sonda, "sondar",
                        lambda **kw: vistos.append(kw["grupos"]) or "ok")
    monkeypatch.setattr(repo, "busca_dos_novos_ligada", lambda: True)
    ligadas = {governanca.FLAG_SONDA_PAGINADA}
    monkeypatch.setattr(repo, "flag_lida", lambda nome: nome in ligadas)
    item = {"descricao": "ENVELOPE BRANCO 260MMX360MM ESPECIFICAÇÃO:"}
    ultima = {"criado_em": "2026-12-20T10:00:00+00:00"}
    fonte = PNCPIndice(lambda *a, **k: [])
    cotacoes.sondar_novidade(item, ultima, [fonte])
    ligadas.add(governanca.FLAG_BUSCA_POR_MEDIDA)
    cotacoes.sondar_novidade(item, ultima, [fonte])
    assert ["envelope", "branco", "260", "360"] not in vistos[0]
    assert ["envelope", "branco", "260", "360"] in vistos[1]
