"""Atalhos locais não devem substituir perguntas de conteúdo."""
import pytest

from src import govbot


@pytest.fixture
def contexto():
    return govbot.GovBotContext("teste", 2, documento="etp", campo_em_foco="objeto")


@pytest.mark.parametrize("pedido", [
    "Quem responde pela pesquisa de preços?",
    "Posso compartilhar o ETP?",
    "Como justificar a falta de três preços?",
    "Qual o desfecho do processo?",
    "Onde encontro o edital?",
    "Como comparar propostas?",
    "Qual campo usar para o preço?",
    "Me ajuda a redigir o objeto?",
    "Qual a localização da entrega?",
    "Como desfazer um contrato?",
    "O que falta para caracterizar emergência?",
    "Compare preços de fornecedores",
])
def test_pergunta_de_conteudo_chega_ao_motor(contexto, pedido):
    chamadas = []

    def motor(*args, **kwargs):
        chamadas.append(kwargs["finalidade"])
        return (
            '{"intent":"explain_current","response":"Resposta de teste",'
            '"target":null,"payload":{},"sources":[]}'
        )

    resposta = govbot.consultar_ia(contexto, pedido, motor)
    assert chamadas == ["govbot"]
    assert resposta.response == "Resposta de teste"


@pytest.mark.parametrize(("pedido", "acao"), [
    ("Onde estou?", "explain_current"),
    ("Em qual campo estou?", "explain_current"),
    ("O que falta preencher neste processo?", "show_missing_information"),
    ("O que está faltando?", "show_missing_information"),
    ("Quais são as pendências?", "show_missing_information"),
    ("Compare com o documento anterior", "compare_with_previous_document"),
    ("Desfaça a última alteração.", "undo_last_change"),
    ("Por favor, reverta a última mudança!", "undo_last_change"),
    ("O que preencher?", "explain_current"),
])
def test_atalho_explicito_continua_local(contexto, pedido, acao):
    assert govbot.orientacao_local(contexto, pedido).action == acao
