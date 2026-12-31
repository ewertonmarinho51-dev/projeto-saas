"""Planilha do fornecedor (só o preço muda) e cópia das propostas no relatório."""

from __future__ import annotations

import hashlib
import io
import uuid
import zipfile

import pytest
from openpyxl import load_workbook

from src import arquivo_isolado
from src import proposta_fornecedor as proposta
from src.arquivo_seguro import ArquivoRecusado

A, B, C = (str(uuid.uuid4()) for _ in range(3))
ITENS = [{"id": A, "numero": 1, "descricao": "CANETA azul", "unidade": "UN", "quantidade": "10.0000"},
         {"id": B, "numero": 2, "descricao": '=HYPERLINK("http://x")', "unidade": "CX", "quantidade": "2.5000"},
         {"id": C, "numero": 3, "descricao": "PAPEL", "unidade": "RESMA", "quantidade": None}]


def _modelo() -> bytes:
    return proposta.gerar_planilha("Município Fictício", "Ofício 1/2026", ITENS)


def _editar(mudar, dados=None) -> bytes:
    livro = load_workbook(io.BytesIO(dados or _modelo()))
    mudar(livro)
    saida = io.BytesIO()
    livro.save(saida)
    return saida.getvalue()


def _ler(dados):
    return proposta.conferir_planilha(arquivo_isolado.executar("planilha_da_proposta", dados), ITENS)


def test_so_a_coluna_de_preco_e_editavel():
    folha = load_workbook(io.BytesIO(_modelo())).active
    livres = {c.coordinate for linha in folha.iter_rows() for c in linha if not c.protection.locked}
    assert folha.protection.sheet and livres == {"E5", "E6", "E7"}
    assert folha["B6"].data_type == "s" and folha["B6"].value.startswith("'=")      # texto, não fórmula


@pytest.mark.parametrize("valor,espera", [
    (12.34, "12.34"), (0.1, "0.1"), (1234, "1234"), ("1.234,56", "1234.56"), ("R$ 9,9", "9.9"),
    ("0,0001", "0.0001"), (999999999, "999999999")])
def test_preco_chega_exato(valor, espera):
    def mudar(livro):
        livro.active["E5"] = valor
    lido = _ler(_editar(mudar))
    assert lido == {"precos": [{"item_id": A, "valor_unitario": espera}], "erros": [], "nao_cotados": [B, C]}


@pytest.mark.parametrize("valor", [0, -1, 1.23456, "1.234", "dez", True, 1e12, "NaN", "Infinity", "1e5"])
def test_preco_torto_e_erro_na_linha_e_nao_vira_nao_cotado(valor):
    def mudar(livro):
        livro.active["E5"] = valor
    lido = _ler(_editar(mudar))
    assert lido["precos"] == [] and [(e["linha"], e["numero"]) for e in lido["erros"]] == [(5, 1)]
    assert lido["nao_cotados"] == [B, C]


def test_linhas_trocadas_de_lugar_seguem_o_codigo():
    def mudar(livro):
        f = livro.active
        f["E5"], f["E6"] = 1, 2
        um, dois = ([f.cell(n, k).value for k in range(1, 7)] for n in (5, 6))
        for k in range(6):
            f.cell(5, k + 1, dois[k]), f.cell(6, k + 1, um[k])
    lido = _ler(_editar(mudar))
    assert {p["item_id"]: p["valor_unitario"] for p in lido["precos"]} == {A: "1", B: "2"} and not lido["erros"]


@pytest.mark.parametrize("celula,valor,trecho", [
    ("B5", "CANETA vermelha", "alterada"), ("C5", "CX", "alterada"), ("D5", "1000", "alterada"),
    ("F5", str(uuid.uuid4()), "não é deste pedido"), ("F5", None, "não é deste pedido"),
    ("F6", A, "mais de uma vez"), ("H5", "obs", "fora das colunas"), ("A9", "x", "não é deste pedido")])
def test_celula_protegida_adulterada_e_recusada(celula, valor, trecho):
    def mudar(livro):
        livro.active["E5"] = 5
        livro.active[celula] = valor
    assert any(trecho in e["mensagem"] for e in _ler(_editar(mudar))["erros"])


def test_item_apagado_aparece_como_erro():
    lido = _ler(_editar(lambda livro: livro.active.delete_rows(7)))
    assert [(e["numero"], e["mensagem"]) for e in lido["erros"]] == [(3, "O item não está na planilha.")]


def _com_parte(nome, conteudo):
    saida = io.BytesIO(_modelo())
    with zipfile.ZipFile(saida, "a") as z:
        z.writestr(nome, conteudo)
    return saida.getvalue()


@pytest.mark.parametrize("dados,trecho", [
    (lambda: _editar(lambda l: l.active.__setitem__("E5", "=1+1")), "fórmula"),
    (lambda: _editar(lambda l: l.create_sheet("outra")), "uma aba"),
    (lambda: _editar(lambda l: l.active.__setitem__("E4", "Preço")), "não é o modelo"),
    (lambda: _com_parte("xl/vbaProject.bin", b"x"), "macro"),
    (lambda: _com_parte("xl/embeddings/o.bin", b"x"), "embutido"),
    (lambda: _com_parte("xl/externalLinks/externalLink1.xml", b"<x/>"), "vínculo"),
    (lambda: b"%PDF-1.4", "válido"), (lambda: b"", "válido"), (lambda: b"x" * (1024 * 1024 + 1), "1 MB")])
def test_arquivo_que_nao_e_o_modelo(dados, trecho):
    with pytest.raises(ArquivoRecusado, match=trecho):
        _ler(dados())


def _pdf(texto, paginas=1):
    import pymupdf

    doc = pymupdf.open()
    for n in range(paginas):
        doc.new_page().insert_text((72, 72), f"{texto} {n + 1}")
    return doc.tobytes()


def _proposta(nome, paginas=1):
    dados = _pdf(nome, paginas)
    return {"fornecedor": nome, "cnpj": "11.222.333/0001-81", "protocolo": f"CE-{nome}",
            "recebida_em": "29/12/2026 10:00", "sha256": hashlib.sha256(dados).hexdigest(), "conteudo": dados}


def test_copia_traz_folha_com_origem_e_hash_na_ordem():
    import pymupdf

    propostas = [_proposta("ALFA", 2), _proposta("BETA")]
    saida = arquivo_isolado.executar("anexar_propostas", proposta.empacotar(_pdf("RELATORIO", 3), propostas))
    textos = [p.get_text() for p in pymupdf.open(stream=saida, filetype="pdf")]
    assert len(textos) == 3 + (1 + 2) + (1 + 1)
    assert "CE-ALFA" in textos[3] and propostas[0]["sha256"] in textos[3] and "não verificou" in textos[3]
    assert "ALFA 1" in textos[4] and "ALFA 2" in textos[5] and "CE-BETA" in textos[6] and "BETA 1" in textos[7]


def test_copia_recusa_paginas_demais():
    with pytest.raises(ArquivoRecusado, match="páginas demais"):
        arquivo_isolado.executar("anexar_propostas",
                                 proposta.empacotar(_pdf("R"), [_proposta("ALFA", proposta.MAX_PAGINAS_DAS_PROPOSTAS + 1)]))
