"""Peças comuns da bancada: itens, divisão AJUSTE × TESTE, banco e sistemas."""
from __future__ import annotations

import gzip
import hashlib
import json
import pathlib
import sys
import unicodedata
from dataclasses import dataclass

RAIZ = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(RAIZ))
AQUI = pathlib.Path(__file__).resolve().parent
DSN = "host=/tmp port=5544 user=postgres"
LIMITE_DO_GRUPO = 500
RESERVADO = "lote_210_val"          # validação final: a bancada nunca abre


@dataclass(frozen=True)
class Item:
    id: str
    descricao: str
    unidade: str
    lote: str           # expediente | construcao
    parte: str          # ajuste | teste


def _parte(descricao: str) -> str:
    """Divisão POR FAMÍLIA (palavra que nomeia o produto): os cinco DPS ficam
    do mesmo lado, senão a regra ajustada num deles pontuaria nos outros."""
    from src.precos.inteligencia.nucleo import perfil

    marca = hashlib.sha256(("irp-1|" + perfil(descricao).cabeca).encode()).digest()[0]
    return "teste" if marca % 2 else "ajuste"


def itens() -> list[Item]:
    dev = json.loads((RAIZ / "tests/fixtures/lote_210_dev.json").read_text("utf-8"))["itens"]
    obra = json.loads((AQUI / "itens_construcao.json").read_text("utf-8"))["itens"]
    saida = [Item(f"E{n}", i["descricao"], i.get("unidade") or "", "expediente",
                  _parte(i["descricao"])) for n, i in enumerate(dev, 1)]
    for i in obra:
        i = i if isinstance(i, dict) else dict(zip(("id", "descricao", "unidade"), i))
        saida.append(Item(i["id"], i["descricao"], i["unidade"], "construcao",
                          _parte(i["descricao"])))
    return saida


def corpus() -> list[dict]:
    """Linhas do índice (recorte por família) mais 25 mil distratores."""
    with gzip.open(AQUI / "corpus_familias.json.gz", "rt", encoding="utf-8") as f:
        familias = json.load(f)["linhas"]
    with gzip.open(RAIZ / "scripts/bench_indice/corpus_amostra.json.gz", "rt",
                   encoding="utf-8") as f:
        amostra = json.load(f)["linhas"]
    saida = [{"id_externo": f"F{i}", "descricao": x[0], "unidade": x[1], "codigo": x[2] or "",
              "compras": bool(x[3])} for i, x in enumerate(familias)]
    vistos: set[str] = set()
    for x in amostra:
        if x[0] not in vistos:
            vistos.add(x[0])
            saida.append({"id_externo": f"D{len(vistos)}", "descricao": x[0], "unidade": "",
                          "codigo": "", "compras": False})
    return saida


def catalogo() -> tuple[list[tuple[str, str]], dict[str, tuple[str, str]]]:
    """(grupos (código, nome), CATMAT → grupo). O nome faz as vezes do código."""
    with gzip.open(AQUI / "catalogo_nomes.json.gz", "rt", encoding="utf-8") as f:
        linhas = json.load(f)["linhas"]
    return ([(n, n) for n, _, _ in linhas],
            {str(c): (n, n) for n, _, codigos in linhas for c in codigos})


def sem_acento(texto: str) -> str:
    base = unicodedata.normalize("NFKD", texto)
    return " ".join("".join(c for c in base if not unicodedata.combining(c)).lower().split())


def carregar_banco(conexao, linhas: list[dict]) -> None:
    conexao.execute("truncate precos_pncp_resultados; truncate precos_interno.busca")
    with conexao.cursor().copy(
            "copy precos_pncp_resultados(id_externo,descricao,descricao_busca,unidade,"
            "codigo_catalogo,plataforma,uf,data_resultado) from stdin") as copia:
        for x in linhas:
            copia.write_row((x["id_externo"], x["descricao"], sem_acento(x["descricao"]),
                             x["unidade"], x["codigo"] or None,
                             "Compras.gov.br" if x["compras"] else "outra", "PA", "2026-10-01"))
    conexao.execute("insert into precos_interno.busca select id_externo,data_resultado,"
                    "data_resultado,uf,true,busca from precos_pncp_resultados")
    conexao.commit()
    conexao.autocommit = True
    conexao.execute("analyze")


def buscar_no_banco(conexao, termos: list[str], limite: int = 50) -> list[dict]:
    """A RPC que está em produção (0064), sem modificação."""
    return [dict(zip(("id_externo", "descricao", "unidade", "codigo"), r)) for r in
            conexao.execute("select id_externo, descricao, unidade, codigo_catalogo "
                            "from precos_pncp_buscar_camadas(%s, null, null, null, %s)",
                            (list(termos), limite)).fetchall()]


# ---------------------------------------------------------------------------
# Sistemas comparados
# ---------------------------------------------------------------------------
class Compras:
    """O caminho do Compras.gov: todas as compras de um grupo do catálogo.
    Aqui, as linhas do recorte cujo CATMAT pertence ao grupo."""

    def __init__(self, linhas: list[dict], grupo_do_codigo: dict) -> None:
        self.por_grupo: dict[str, list[dict]] = {}
        for x in linhas:
            grupo = grupo_do_codigo.get(x["codigo"])
            if grupo:
                self.por_grupo.setdefault(grupo[0], []).append(x)

    def do_grupo(self, codigo: str, limite: int = LIMITE_DO_GRUPO) -> list[dict]:
        return self.por_grupo.get(codigo, [])[:limite]


def recuperar_hoje(conexao, compras: Compras, catalogo_atual, item: Item) -> dict[str, dict]:
    """A recuperação do motor na `main`: índice do PNCP (descrição, medida e
    variantes locais, com o filtro de metade dos termos) e os grupos do
    catálogo que `Catalogo.pdms_para` escolhe."""
    from src.precos import expansao, pncp_indice
    from src.precos.fontes import Consulta

    consulta = Consulta(descricao=item.descricao,
                        termos_alternativos=tuple(expansao.variantes_locais(item.descricao)))
    fonte = pncp_indice.PNCPIndice(lambda *a, **k: [], por_medida=True)
    achadas: dict[str, dict] = {}
    for termos in pncp_indice.grupos_da_consulta(consulta, por_medida=True):
        for linha in buscar_no_banco(conexao, termos):
            if fonte._casa(termos, linha["descricao"]):
                achadas[linha["id_externo"]] = linha
    for texto in (*consulta.termos_alternativos[:2], item.descricao):
        for grupo in catalogo_atual.pdms_para(texto):
            for linha in compras.do_grupo(grupo["codigo"]):
                achadas[linha["id_externo"]] = linha
    return achadas


class _Fonte:
    def __init__(self, descricao: str) -> None:
        self.descricao_original = descricao


def aceita_hoje(item: Item, linha: dict, *, provado: bool) -> bool:
    """As barreiras técnicas da cesta automática na `main`: identidade por
    descrição, equivalência e atributos (`provado` = flag
    `precos_atributo_provado`). Sem preço, data, quantidade nem conversão de
    embalagem — que só tiram linhas, então isto é o TETO do motor atual."""
    from src.precos import atributos, equivalencia, matching
    from src.precos.estatistica import PISO_COMPARABILIDADE

    if atributos.conflito(item.descricao, linha["descricao"], unidade_item=item.unidade,
                          unidade_fonte=linha["unidade"], rigor=provado) is not None:
        return False
    semelhanca = matching._fator_descricao(item.descricao, _Fonte(linha["descricao"])).score
    classe = equivalencia.classificar(item.descricao, linha["descricao"],
                                      unidade_item=item.unidade, unidade_fonte=linha["unidade"],
                                      semelhanca=semelhanca)
    identidade = semelhanca
    if classe is not None:
        if not equivalencia.elegivel_automatica(classe.classe):
            return False
        if classe.classe == equivalencia.EQUIVALENTE:
            identidade = max(identidade, equivalencia.IDENTIDADE_EQUIVALENTE)
    return identidade >= PISO_COMPARABILIDADE


def recuperar_novo(conexao, compras: Compras, grupos_do_catalogo, grupo_do_codigo,
                   vocabulario, item: Item):
    """A camada nova inteira: grupo conferido, plano em níveis e, se nenhum
    grupo pelo nome for confiável, o grupo votado pelos aceitos."""
    from src.precos.inteligencia import grupos, plano

    confiaveis, _ = grupos.escolher(item.descricao, grupos_do_catalogo)

    def buscar(passo):
        if passo.nivel == plano.GRUPO:
            return compras.do_grupo(passo.codigo)
        return buscar_no_banco(conexao, list(passo.termos))

    passos = plano.montar(item.descricao, grupos=[g.codigo for g in confiaveis],
                          vocabulario=vocabulario)
    resultado = plano.executar(item.descricao, passos, buscar, unidade=item.unidade)
    votado = None
    if not confiaveis:
        votado = grupos.por_votacao((c.linha.get("codigo") for c in resultado.aceitos),
                                    grupo_do_codigo.get)
        if votado:
            passos = [plano.Passo(plano.GRUPO, codigo=votado.codigo, porque=votado.motivo), *passos]
            resultado = plano.executar(item.descricao, passos, buscar, unidade=item.unidade)
    return resultado, confiaveis or ([votado] if votado else [])


def vocabulario_do_banco(conexao, minimo: int = 3):
    """Palavras distintas do índice (`ts_stat`), com ao menos `minimo` linhas."""
    from src.precos.inteligencia.plano import Vocabulario

    linhas = conexao.execute(
        "select word from ts_stat('select to_tsvector(''simple'', descricao_busca) "
        "from precos_pncp_resultados') where ndoc >= %s and length(word) > 3", (minimo,))
    return Vocabulario(r[0] for r in linhas.fetchall())
