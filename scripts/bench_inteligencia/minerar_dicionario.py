#!/usr/bin/env python3
"""
Preenche a evidência do dicionário de equivalências a partir do corpus.

A PROPOSTA (quais formas nomeiam o mesmo produto) é escrita por pessoa em
`src/precos/inteligencia/dicionario.json`. Este script não propõe nada: para
cada forma, procura no corpus descrições que trazem as DUAS formas na mesma
linha ("BLOCO AUTOADESIVO, POST-IT 76X76"), grava quantas há e até três
trechos literais. Forma sem linha nenhuma derruba a execução.

    python scripts/bench_inteligencia/minerar_dicionario.py [--conferir]
"""
import gzip
import json
import pathlib
import sys

RAIZ = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(RAIZ))
from src.precos.inteligencia import dicionario as dic  # noqa: E402

JANELA = 160      # só o começo da descrição: edital inteiro numa linha não prova nada


def corpus() -> list[str]:
    linhas: list[str] = []
    for arquivo in ("bench_inteligencia/corpus_familias.json.gz",
                    "bench_indice/corpus_amostra.json.gz"):
        with gzip.open(RAIZ / "scripts" / arquivo, "rt", encoding="utf-8") as f:
            linhas += [str(linha[0]) for linha in json.load(f)["linhas"]]
    return list(dict.fromkeys(" ".join(x.split()) for x in linhas))


def evidencias(formas: list[str], linhas: list[tuple[str, frozenset]]) -> dict:
    base = dic.chaves(formas[0])
    saida = {}
    for forma in formas[1:]:
        outra = dic.chaves(forma)
        juntas = sorted({t for t, p in linhas if base <= p and outra <= p},
                        key=lambda t: (len(t), t))
        saida[forma] = {"linhas": len(juntas), "trechos": [t[:JANELA] for t in juntas[:3]]}
    return saida


def main() -> int:
    bruto = json.loads(dic.ARQUIVO.read_text(encoding="utf-8"))
    linhas = [(t, dic.chaves(t[:JANELA])) for t in corpus()]
    faltam, mudou = [], False
    for entrada in [e for secao in dic.SECOES for e in bruto[secao]]:
        nova = evidencias(entrada["formas"], linhas)
        faltam += [(entrada["id"], f) for f, e in nova.items() if not e["linhas"]]
        mudou |= entrada.get("evidencias") != nova
        entrada["evidencias"] = nova
    for id_, forma in faltam:
        print(f"SEM EVIDÊNCIA: {id_} — {forma}")
    if "--conferir" in sys.argv:
        print("divergente" if mudou else "evidências conferem com o corpus")
        return int(mudou or bool(faltam))
    dic.ARQUIVO.write_text(json.dumps(bruto, ensure_ascii=False, indent=1) + "\n",
                           encoding="utf-8")
    print(f"{len(bruto['entradas'])} entradas, {len(bruto['armadilhas'])} armadilhas")
    return int(bool(faltam))


if __name__ == "__main__":
    raise SystemExit(main())
