#!/usr/bin/env python3
"""
Grupo do catálogo atribuído a cada item de TESTE: hoje × camada nova.

O juízo é leitura assistida única: `ERRADOS` lista, por item, os grupos que
são de outro produto. Grupo genérico que contém o produto (PINCEL) não conta
como erro; "sem grupo" é contado à parte, pois deixa a busca para o texto.
"""
import json

import avaliar
from comum import AQUI

ERRADOS = {
    **dict.fromkeys(("E84", "E85", "E86", "E87", "E88"),
                    {"PINCEL PINTURA PREDIAL MATERIAL CERDAS", "PINCEL PINTURA PREDIAL"}),
    **dict.fromkeys(("E14", "E15", "E16"), {"CLIPE PARA ANEURISMA"}),
    **dict.fromkeys(("E24", "E25", "E26", "E27"), {"ENVELOPE PARA CONVITE"}),
    **dict.fromkeys(("C135", "C139", "C143"), {"DISJUNTOR ALTA TENSÃO"}),
    **dict.fromkeys(("E49", "E50"), {"GRAMPO FIXAÇÃO"}),
    "E22": {"CORDÃO VEDAÇÃO"}, "C251": {"LINHA COSTURA", "LINHA SANGUE"},
    "C303": {"ÓLEO DE PEROBA", "ÓLEO DIESEL"}, "E90": {"PISTOLA PINTURA"},
    "C131": {"DISCO CORTE DIÂMETRO", "DISCO CORTE", "UNIDADE DISCO"},
    "E51": {"GRAMPO - CARGA PARA GRAMPEADOR CIRÚRGICO"}, "E60": {"ORGANIZADOR CABOS"},
    "E95": {"REFIL CARIMBO"}, "E11": {"CAIXA ACÚSTICA"}, "E82": {"PILHA RECARREGAVEL"},
    "C383": {"VERNIZ DENTÁRIO"}, "C107": {"CIMENTO ODONTOLÓGICO"}, "C39": {"BUCHA AMORTECEDOR"},
    "C375": {"TUBO ACRÍLICO"}, "C379": {"TUBO ACRÍLICO"}, "C15": {"ADITIVO RADIADOR"},
    "C23": {"ARGAMASSA REFRATARIA"}, "C323": {"PREGO SEM CABEÇA"}, "C11": {"ADAPTADOR CONECTOR"},
    "E7": {"BOBINA PAPEL SENHA"}, "E55": {"LIVRO ATA"}, "C307": {"PARAFUSO COM PORCA"},
    "E101": {"TINTA ACRÍLICA"},
}


def main() -> int:
    grupos = {i: g for r in ("", "_2") for i, g in json.loads(
        (AQUI / f"grupos_teste{r}.json").read_text("utf-8")).items()}
    for sistema in ("hoje", "novo"):
        listas = {i: g[sistema] for i, g in grupos.items()}
        print({"sistema": sistema, "itens": len(listas),
               "sem_grupo": sum(not g for g in listas.values()),
               "primeiro_errado": sum(bool(g) and g[0] in ERRADOS.get(i, ()) for i, g in listas.items()),
               "algum_errado": sum(bool(set(g) & ERRADOS.get(i, set())) for i, g in listas.items())})
    return 0


def coletar() -> None:
    """Refaz os dois arquivos (precisa do banco local)."""
    sufixo = f"_{avaliar.RODADA}" if avaliar.RODADA != 1 else ""
    saida = avaliar.rodar(avaliar.sortear_itens())
    (AQUI / f"grupos_teste{sufixo}.json").write_text(json.dumps(
        {i: {"hoje": x["grupos_hoje"], "novo": x["grupos"]} for i, x in saida.items()},
        ensure_ascii=False, indent=0), "utf-8")


if __name__ == "__main__":
    import sys

    if sys.argv[1:2] == ["medir"]:          # medir [2]: mesma rodada de avaliar.py
        coletar()
    raise SystemExit(main() if sys.argv[1:2] != ["medir"] else 0)
