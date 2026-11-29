#!/usr/bin/env python
"""
Carga sintética da bancada do índice do PNCP, a partir de descrições REAIS.

Cada linha nova é uma descrição da amostra de produção
(`corpus_amostra.json.gz`) com os números trocados por vizinhos e, às vezes,
uma palavra a mais do próprio vocabulário: o volume cresce sem virar cópia, e
a distribuição de palavras continua a do PNCP. A data se espalha de 2023 a
hoje (é como a carga histórica vai ficar), a UF segue a amostra.

    python carga.py --dsn ... --ate 5000000 [--largo]

Acrescenta até o total pedido (idempotente por id): rodar com 1M, depois 5M,
depois 10M acrescenta só a diferença. `--largo` grava também a tabela larga
(com `bruto` do tamanho médio de produção, 1,36 KB).
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import random
import re
import time
from datetime import date, timedelta
from pathlib import Path

AQUI = Path(__file__).resolve().parent
NUMERO = re.compile(r"\d+(?:[.,]\d+)?")
INICIO, FIM = date(2023, 1, 1), date(2026, 11, 28)
DIAS = (FIM - INICIO).days


def _amostra():
    with gzip.open(AQUI / "corpus_amostra.json.gz", "rt", encoding="utf-8") as f:
        return json.load(f)["linhas"]


def _gerador(semente: int):
    linhas = _amostra()
    vocab = sorted({p for d, _, _ in linhas for p in d.split() if p.isalpha() and len(p) > 3})
    rnd = random.Random(semente)

    def numero(m: re.Match) -> str:
        texto = m.group(0)
        if rnd.random() < 0.5:
            return texto
        try:
            valor = float(texto.replace(",", "."))
        except ValueError:
            return texto
        novo = max(1, valor * rnd.choice((0.5, 0.75, 1.25, 1.5, 2, 3)))
        return str(int(novo)) if "," not in texto and "." not in texto else f"{novo:.1f}".replace(".", ",")

    def linha():
        descricao, uf, _ = rnd.choice(linhas)
        descricao = NUMERO.sub(numero, descricao)
        if rnd.random() < 0.3:
            descricao += " " + rnd.choice(vocab)
        dia = INICIO + timedelta(days=rnd.randrange(DIAS + 1))
        return descricao, (uf or "PA")[:2], dia.isoformat()

    return linha


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dsn", default=os.environ.get("BENCH_DSN", ""))
    ap.add_argument("--ate", type=int, required=True)
    ap.add_argument("--largo", action="store_true")
    args = ap.parse_args()
    import psycopg

    with psycopg.connect(args.dsn, autocommit=True) as c:
        ja = c.execute("select count(*) from enxuto").fetchone()[0]
        falta = args.ate - ja
        print(f"enxuto: {ja} linhas; acrescentando {max(0, falta)}", flush=True)
        if falta <= 0:
            return 0
        linha = _gerador(semente=ja)
        bruto = os.urandom(680).hex()          # 1.360 caracteres, incompressíveis
        c.execute("create unlogged table if not exists estagio "
                  "(id_externo text, descricao_busca text, uf char(2), data_resultado date)")
        inicio = time.monotonic()
        lote = 500_000
        for base in range(ja, args.ate, lote):
            fim = min(base + lote, args.ate)
            c.execute("truncate estagio")
            with c.cursor().copy("copy estagio from stdin") as copia:
                for n in range(base, fim):
                    d, uf, dia = linha()
                    copia.write_row((f"b{n}", d, uf, dia))
            c.execute("insert into enxuto (id_externo, data_resultado, uf, busca) "
                      "select id_externo, data_resultado, uf, "
                      "to_tsvector('portuguese'::regconfig, descricao_busca) from estagio")
            if args.largo:
                c.execute("insert into largo (id_externo, descricao_busca, data_resultado, uf, bruto) "
                          "select id_externo, descricao_busca, data_resultado, uf, %s from estagio",
                          (bruto,))
            print(f"  {fim} linhas ({time.monotonic() - inicio:.0f} s)", flush=True)
        c.execute("drop table estagio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
