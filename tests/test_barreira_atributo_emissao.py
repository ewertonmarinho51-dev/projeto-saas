"""
Barreira por atributo NA EMISSÃO (auditoria de 31/12/2026, §7 de
`docs/auditoria/2026-12-31-cotacao-383-itens.md`).

A barreira (`atributos.conflito_da_referencia`) agia só na busca; a
cesta GRAVADA — formada antes dela, ou com inclusão manual — seguia
emitível com preço de outro produto ou medida. Aqui se prova que a
conferência de emissão (`emissao.conferir_cestas`) aplica a mesma regra
às referências `NA_CESTA` e:

* trava com o item, a referência e o motivo quando a fonte CONTRADIZ o
  item (luva de 20 mm para pedido de 40 mm; haste de 40 cm para 35 cm —
  casos reais da tabela do §7);
* deixa passar a equivalência comercial (vergalhão de 10 mm com 3/8";
  fita de 25 mm com 24 mm), que a auditoria diz NÃO ser erro;
* não olha referência fora da cesta (`candidate`, `rejected`);
* não tem exceção por número nem por descrição do item.
"""

import pytest

from src.precos import cesta, cotacoes, emissao
from src.precos import repositorio as repo
from src.precos.documento_cotacao import ErroDeRenderizacao


def _item(numero, descricao):
    return {"id": f"i{numero}", "numero": numero, "descricao": descricao,
            "estado": "completed"}


def _ref(rid, descricao, status="selected", fonte="PNCP — Prefeitura X"):
    return {"id": rid, "status": status, "descricao_original": descricao,
            "fonte_id": "pncp", "fonte_nome": fonte, "id_externo": rid,
            "natureza_valor": "homologado", "unidade_original": "UN",
            "unidade_normalizada": "UN", "valor_unitario_original": "10.00",
            "valor_unitario_normalizado": "10.00"}


LUVA = _item(270, "LUVA DE CORRER SOLDAVEL 40 MM")
HASTE = _item(184, 'HASTE P/ GANCHO 5/16" X 35 CM')
VERGALHAO = _item(410, "VERGALHAO CA-50 10 MM")
FITA = _item(120, "FITA CREPE 25 MM X 50 M")


@pytest.fixture(autouse=True)
def _sem_banco(monkeypatch):
    monkeypatch.setattr(cotacoes, "politica_automatica", lambda: None)
    monkeypatch.setattr(repo, "referencias_decididas_por_humano",
                        lambda *a: [])


def _conferir(itens, referencias):
    emissao.conferir_cestas({"id": "p1"}, itens, referencias)


# ---------------------------------------------------------------------------
# Trava
# ---------------------------------------------------------------------------
def test_cesta_gravada_com_outra_medida_trava_com_item_referencia_e_motivo():
    referencias = {"i270": [_ref("r1", "LUVA DE CORRER SOLDAVEL 40 MM"),
                            _ref("r2", "LUVA DE CORRER SOLDAVEL 20 MM",
                                 fonte="Compras.gov — UASG 1")]}
    with pytest.raises(ErroDeRenderizacao) as erro:
        _conferir([LUVA], referencias)
    mensagem = str(erro.value)
    assert mensagem.startswith("O relatório não pode ser gerado")
    assert "item 270" in mensagem
    assert "LUVA DE CORRER SOLDAVEL 20 MM" in mensagem
    assert "Compras.gov — UASG 1" in mensagem
    assert "20 mm na fonte; o item pede 40 mm" in mensagem
    # a referência correta não é acusada
    assert "SOLDAVEL 40 MM»" not in mensagem


def test_pendencia_estruturada_diz_item_referencia_e_motivo():
    referencias = {"i184": [_ref("r9", 'HASTE P/ GANCHO 5/16" X 40 CM')]}
    (pendencia,) = cesta.contradicoes_na_cesta([HASTE], referencias)
    assert pendencia["numero"] == 184 and pendencia["item_id"] == "i184"
    assert pendencia["referencia_id"] == "r9"
    assert pendencia["referencia"] == 'HASTE P/ GANCHO 5/16" X 40 CM'
    assert pendencia["atributo"] == "medida"
    assert "produto diferente do item (medida)" in pendencia["motivo"]


def test_sinalizada_warning_tambem_esta_na_cesta_e_trava():
    referencias = {"i270": [_ref("r2", "LUVA DE CORRER SOLDAVEL 20 MM",
                                 status="warning")]}
    with pytest.raises(ErroDeRenderizacao, match="item 270"):
        _conferir([LUVA], referencias)


def test_inclusao_manual_nao_tem_excecao():
    """Preço incluído por pessoa também passa pela regra: a auditoria
    cobre exatamente as inclusões manuais."""
    linha = _ref("r2", "LUVA DE CORRER SOLDAVEL 20 MM")
    linha["fonte_id"] = "manual"
    with pytest.raises(ErroDeRenderizacao, match="item 270"):
        _conferir([LUVA], {"i270": [linha]})


@pytest.mark.parametrize("numero", [1, 270, 999])
def test_sem_excecao_por_numero_do_item(numero):
    item = {**LUVA, "id": f"x{numero}", "numero": numero}
    referencias = {f"x{numero}": [_ref("r2", "LUVA DE CORRER SOLDAVEL 20 MM")]}
    assert len(cesta.contradicoes_na_cesta([item], referencias)) == 1


def test_varios_itens_e_lista_limitada_com_o_resto_contado(monkeypatch):
    monkeypatch.setattr(emissao, "LIMITE_DE_CONTRADICOES", 1)
    referencias = {"i270": [_ref("r2", "LUVA DE CORRER SOLDAVEL 20 MM")],
                   "i184": [_ref("r9", 'HASTE P/ GANCHO 5/16" X 40 CM')]}
    with pytest.raises(ErroDeRenderizacao) as erro:
        _conferir([LUVA, HASTE], referencias)
    mensagem = str(erro.value)
    assert "item 184" in mensagem          # ordenado pelo número do item
    assert "item 270" not in mensagem and "e mais 1 referência(s)" in mensagem


def test_teto_e_contradicao_saem_juntos(monkeypatch):
    class Politica:
        teto_de_emissao = 1

    monkeypatch.setattr(cotacoes, "politica_automatica", lambda: Politica())
    referencias = {"i270": [_ref("r1", "LUVA DE CORRER SOLDAVEL 40 MM"),
                            _ref("r2", "LUVA DE CORRER SOLDAVEL 20 MM")]}
    with pytest.raises(ErroDeRenderizacao) as erro:
        _conferir([LUVA], referencias)
    mensagem = str(erro.value)
    assert "limite de 1" in mensagem and "20 mm na fonte" in mensagem


# ---------------------------------------------------------------------------
# Passa
# ---------------------------------------------------------------------------
def test_equivalencia_comercial_passa():
    referencias = {
        "i410": [_ref("v1", "VERGALHAO CA-50 3/8\""),
                 _ref("v2", "VERGALHAO CA 50 3/8 POL"),
                 _ref("v3", "VERGALHAO CA-50 10 MM")],
        "i120": [_ref("f1", "FITA CREPE 24MM X 50M"),
                 _ref("f2", "FITA CREPE 24 MM X 50 M")],
    }
    assert cesta.contradicoes_na_cesta([VERGALHAO, FITA], referencias) == []
    _conferir([VERGALHAO, FITA], referencias)       # não levanta


def test_referencia_fora_da_cesta_nao_trava():
    referencias = {"i270": [
        _ref("r1", "LUVA DE CORRER SOLDAVEL 40 MM"),
        _ref("r2", "LUVA DE CORRER SOLDAVEL 20 MM", status="candidate"),
        _ref("r3", "LUVA DE CORRER SOLDAVEL 25 MM", status="rejected"),
    ]}
    assert cesta.contradicoes_na_cesta([LUVA], referencias) == []
    _conferir([LUVA], referencias)


def test_item_sem_descricao_nao_e_conferido():
    item = {**LUVA, "descricao": ""}
    referencias = {"i270": [_ref("r2", "LUVA DE CORRER SOLDAVEL 20 MM")]}
    assert cesta.contradicoes_na_cesta([item], referencias) == []
