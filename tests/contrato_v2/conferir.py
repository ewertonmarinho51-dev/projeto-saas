"""
Roda o adaptador numa pasta nova (fora do pacote) e o conferidor do pacote
sobre ela. Sai 0 só se as ÚNICAS divergências forem as declaradas no
relatório: cenários FL não executados e casos originais `bloqueado`.
Qualquer divergência em pares, cenários executados ou seleção reprova.

    python tests/contrato_v2/conferir.py --pacote <pasta do pacote>
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

AQUI = Path(__file__).resolve().parent
SHA_BASE = "c5afa368871c73484daf5a5ee8f3796b15dfb6fc"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pacote", type=Path, required=True)
    ap.add_argument("--fl-pilha", type=Path, default=None,
                    help="FL gravados pelo job api-rls (artefato fl-contrato-v2)")
    args = ap.parse_args()
    saida = Path(tempfile.mkdtemp(prefix="motor-v2-")) / "saida"
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    r = subprocess.run([sys.executable, "-X", "utf8", "-B", str(AQUI / "adaptador.py"),
                        "--pacote", str(args.pacote), "--saida", str(saida),
                        "--sha-base", SHA_BASE,
                        *(["--fl-pilha", str(args.fl_pilha.resolve())] if args.fl_pilha else [])],
                       capture_output=True, text=True, env=env,
                       cwd=AQUI.parent)
    if r.returncode != 0:
        print(r.stdout[-2000:], r.stderr[-2000:])
        return 2
    fora = json.loads(r.stdout.strip().splitlines()[-1])["cenarios_nao_executados"]
    v = subprocess.run([sys.executable, "-I", "-B", "verificar.py", "--resultados", str(saida)],
                       capture_output=True, text=True, encoding="cp1252", errors="replace",
                       env=env, cwd=args.pacote)
    texto = v.stdout + v.stderr
    print(texto)
    linhas = [l for l in texto.splitlines() if l.strip()]
    divergencias = [l for l in linhas
                    if re.match(r"^(cenarios|pares|selecao|originais|rep |[A-Z]{1,3}\d+|SHA|execucao)", l)]
    inesperadas = []
    for l in divergencias:
        if re.match(r"^[A-Z]{2}\d{2}: sem prova de aceite no ensaio$", l):
            continue
        m = re.match(r"^cenarios: ausentes (\[.*?\]), extras \[\]$", l)
        if m and set(eval(m.group(1))) <= set(fora):  # noqa: S307 — lista literal do conferidor
            continue
        inesperadas.append(l)
    total = re.search(r"FALHA: (\d+) diverg", texto)
    esperado = 64 + (1 if fora else 0)
    print(f"cenários não executados: {len(fora)} · divergências: "
          f"{total.group(1) if total else 0} (esperadas {esperado}) · inesperadas: {inesperadas}")
    if inesperadas or (total and int(total.group(1)) != esperado):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
