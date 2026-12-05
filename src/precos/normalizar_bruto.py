"""
Normalização das linhas antigas do índice do PNCP (0061), em lotes, sem
parar a importação.

Cada lote chama `precos_pncp_normalizar_lote` (≤ 2.000 linhas pela chave
primária): o gatilho separa o cabeçalho e confere na hora; a função confere
de novo o lote inteiro contra os originais e DESFAZ o lote se uma linha não
recompuser. Entre lotes, este processo:

  * respeita a pausa do controle (`pausado`) — a mesma do importador;
  * para se o banco crescer mais que `--crescimento-max-gb` desde o início
    (cada lote reescreve a versão da linha; se o autovacuum não acompanhar,
    o disco sobe — e o disco é dinheiro);
  * espera `--pausa-s` e dobra a espera se a ida ao banco passar de
    `--latencia-max-s` (a cotação do usuário e a importação vêm antes);
  * se a ida ao banco FALHAR (tempo esgotado, rede, 5xx), não morre: o lote
    que falhou foi desfeito pelo banco, então reduz o lote à metade, espera
    30 s, 60 s, 120 s… (teto 5 min) e tenta de novo do MESMO ponto. Depois
    de 20 lotes bons o tamanho volta a crescer. Só para após `falhas_max`
    falhas seguidas.

    05/12/2026, medido em produção: um lote de 1.000 passou do tempo limite
    com a importação a 49 mil/h e o processo morreu depois de ~25 mil linhas.

    python -m src.precos.normalizar_bruto [--depois-de ID] [--lote 1000] [--pausa-s 2]
"""
from __future__ import annotations

import argparse
import json
import time
from dataclasses import dataclass, field
from typing import Callable


@dataclass
class Normalizador:
    rpc: Callable[[str, dict], object]          # (nome, parâmetros) -> dados
    controle: Callable[[], dict]
    banco_bytes: Callable[[], int]
    lote: int = 1000
    pausa_s: float = 2.0
    latencia_max_s: float = 1.5
    crescimento_max_gb: float = 0.5
    lote_min: int = 100
    falhas_max: int = 30
    espera_falha_max_s: float = 300.0
    dormir: Callable[[float], None] = time.sleep
    relogio: Callable[[], float] = time.monotonic
    log: Callable[[dict], None] = lambda e: print(json.dumps(e, ensure_ascii=False), flush=True)
    totais: dict = field(default_factory=lambda: {"lotes": 0, "lidas": 0, "normalizadas": 0})

    def rodar(self, depois_de: str = "", maximo_lotes: int | None = None) -> dict:
        inicio_bytes = self.banco_bytes()
        espera = self.pausa_s
        ultimo = depois_de
        lote = self.lote
        falhas = sucessos = 0
        while maximo_lotes is None or self.totais["lotes"] < maximo_lotes:
            try:
                controle = self.controle() or {}
                if controle.get("pausado"):
                    self.log({"evento": "normalizar_pausado", "ultimo": ultimo})
                    self.dormir(60)
                    continue
                if not controle.get("bruto_normalizado"):
                    return self._fim("chave_desligada", ultimo)
                crescimento = (self.banco_bytes() - inicio_bytes) / 2**30
                if crescimento > self.crescimento_max_gb:
                    return self._fim(f"banco cresceu {crescimento:.2f} GB", ultimo)
                antes = self.relogio()
                dados = self.rpc("precos_pncp_normalizar_lote",
                                 {"p_depois_de": ultimo, "p_limite": lote})
            except Exception as erro:  # noqa: BLE001 — tempo esgotado, rede, 5xx
                falhas += 1
                sucessos = 0
                if falhas > self.falhas_max:
                    return self._fim("falhas_seguidas", ultimo)
                lote = max(min(self.lote_min, self.lote), lote // 2)
                espera_falha = min(30.0 * 2 ** (falhas - 1), self.espera_falha_max_s)
                self.log({"evento": "normalizar_falha", "erro": str(erro)[:300],
                          "ultimo": ultimo, "lote": lote, "espera_s": espera_falha,
                          "falhas_seguidas": falhas})
                self.dormir(espera_falha)
                continue
            falhas = 0
            latencia = self.relogio() - antes
            linha = (dados or [{}])[0] if isinstance(dados, list) else (dados or {})
            if int(linha.get("divergentes") or 0):
                # a função já desfez o lote; aqui só para e diz onde
                return self._fim("divergencia", ultimo)
            self.totais["lotes"] += 1
            self.totais["lidas"] += int(linha.get("lidas") or 0)
            self.totais["normalizadas"] += int(linha.get("normalizadas") or 0)
            ultimo = linha.get("ultimo") or ultimo
            self.log({"evento": "normalizar_lote", "ultimo": ultimo,
                      "lidas": linha.get("lidas"), "normalizadas": linha.get("normalizadas"),
                      "lote": lote, "latencia_s": round(latencia, 2), "crescimento_gb": round(crescimento, 3),
                      **self.totais})
            if int(linha.get("lidas") or 0) < lote:
                return self._fim("fim_da_tabela", ultimo)
            sucessos += 1
            if sucessos >= 20 and lote < self.lote:
                lote, sucessos = min(self.lote, lote * 2), 0
            espera = min(espera * 2, 120.0) if latencia > self.latencia_max_s else self.pausa_s
            self.dormir(espera)
        return self._fim("maximo_de_lotes", ultimo)

    def _fim(self, motivo: str, ultimo: str) -> dict:
        resumo = {"evento": "normalizar_fim", "motivo": motivo, "ultimo": ultimo, **self.totais}
        self.log(resumo)
        return resumo


def main(argv=None) -> int:
    from .pncp_indice_servico import armazem_do_banco

    p = argparse.ArgumentParser(prog="normalizar_bruto", description=__doc__.split("\n\n")[0])
    p.add_argument("--depois-de", default="")
    p.add_argument("--lote", type=int, default=1000)
    p.add_argument("--pausa-s", type=float, default=2.0)
    p.add_argument("--latencia-max-s", type=float, default=1.5)
    p.add_argument("--crescimento-max-gb", type=float, default=0.5)
    p.add_argument("--maximo-lotes", type=int, default=None)
    a = p.parse_args(argv)
    cliente = armazem_do_banco()._c  # noqa: SLF001 — o cliente de servidor

    def controle():
        dados = cliente.table("precos_pncp_controle").select("*").eq("id", 1).execute().data
        return (dados or [{}])[0]

    def banco_bytes():
        dados = cliente.rpc("precos_pncp_saude", {}).execute().data
        saude = dados[0] if isinstance(dados, list) and dados else (dados or {})
        return int(saude.get("banco_bytes") or 0)

    normalizador = Normalizador(
        rpc=lambda nome, params: cliente.rpc(nome, params).execute().data,
        controle=controle, banco_bytes=banco_bytes, lote=a.lote, pausa_s=a.pausa_s,
        latencia_max_s=a.latencia_max_s, crescimento_max_gb=a.crescimento_max_gb)
    resumo = normalizador.rodar(a.depois_de, a.maximo_lotes)
    return 0 if resumo["motivo"] in ("fim_da_tabela", "maximo_de_lotes") else 1


if __name__ == "__main__":
    raise SystemExit(main())
