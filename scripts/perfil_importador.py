"""
Onde o importador gasta CPU (03/12/2026). Sem rede por padrão: monta um dia
sintético do Compras.gov (contratações x itens x resultados), passa por
`importar_dia` com o armazém em memória sob cProfile e mede à parte:

  * json.loads das páginas (o que a fonte manda);
  * transformação, validação e hash da linha;
  * a serialização que o cliente do banco faz ao gravar (json.dumps do lote);
  * o custo de CPU de abrir HTTPS sem reaproveitar nada — o `_abrir` antigo
    montava um contexto TLS e fazia um aperto de mão a cada chamada.

`--rede` acrescenta a medida real contra o PNCP (5 chamadas com conexão
nova x 5 na mesma conexão), em tempo de CPU do processo, não de parede.

    python scripts/perfil_importador.py [--contratacoes 300] [--itens 10] [--rede]
"""
from __future__ import annotations

import argparse
import cProfile
import io
import json
import pstats
import ssl
import sys
import time
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))

from src.precos import pncp_indice  # noqa: E402
from src.precos import pncp_integral as pi  # noqa: E402
from tests.test_pncp_integral import DIA, Fonte, _contratacao, _item, _resultado  # noqa: E402


def dia_sintetico(n_contratacoes: int, n_itens: int):
    resultados, contratacoes, itens = [], {}, {}
    for c in range(n_contratacoes):
        controle = f"{10000000000000 + c:014d}-1-{c + 1:06d}/2026"
        id_compra = controle.replace("-", "")[:17].ljust(17, "0")
        contratacoes[id_compra] = _contratacao(controle)
        itens[id_compra] = [_item(i, descricao=f"ITEM {i} DESCRICAO LONGA DE MATERIAL {c}")
                            for i in range(1, n_itens + 1)]
        resultados += [_resultado(controle, i, valor=10.0 + i) for i in range(1, n_itens + 1)]
    return Fonte(resultados, contratacoes, itens, pagina=500)


class ArmazemSerializando(pncp_indice.ArmazemEmMemoria):
    """Grava em memória, mas paga o json.dumps que o cliente HTTP do banco
    paga ao mandar o lote (o upsert vai como JSON no corpo)."""

    serializado_s = 0.0

    def gravar_resultados(self, linhas):
        inicio = time.process_time()
        json.dumps(linhas, ensure_ascii=False, default=str)
        ArmazemSerializando.serializado_s += time.process_time() - inicio
        return super().gravar_resultados(linhas)


def perfil_do_dia(n_contratacoes: int, n_itens: int) -> dict:
    fonte = dia_sintetico(n_contratacoes, n_itens)
    lote = pi.ComprasGovLote(pi.ClienteHttp(pi.Limitador(10_000, dormir=lambda s: None),
                                            abrir=fonte))
    armazem = ArmazemSerializando()
    perfil = cProfile.Profile()
    inicio = time.process_time()
    perfil.enable()
    totais = pi.importar_dia(lote, armazem, DIA)
    perfil.disable()
    cpu = time.process_time() - inicio
    saida = io.StringIO()
    pstats.Stats(perfil, stream=saida).sort_stats("tottime").print_stats(18)
    gravadas = max(1, totais.gravadas)
    return {"precos": totais.gravadas, "cpu_s": round(cpu, 3),
            "cpu_ms_por_preco": round(1000 * cpu / gravadas, 3),
            "serializacao_ms_por_preco": round(1000 * ArmazemSerializando.serializado_s
                                               / gravadas, 3),
            "tempos_internos": {k: round(v, 3) for k, v in totais.tempos.items()},
            "top": saida.getvalue()}


def custo_tls_local(vezes: int = 30) -> dict:
    inicio = time.process_time()
    for _ in range(vezes):
        ssl.create_default_context()
    return {"contexto_tls_ms": round(1000 * (time.process_time() - inicio) / vezes, 2)}


def custo_tls_rede(vezes: int = 6) -> dict:
    """CPU por chamada ao PNCP: o `urlopen` de antes (contexto TLS e aperto de
    mão a cada chamada) contra o `_abrir` de agora (conexão viva)."""
    import urllib.request
    url = ("https://pncp.gov.br/api/consulta/v1/contratacoes/publicacao?dataInicial=20261101"
           "&dataFinal=20261101&codigoModalidadeContratacao=6&pagina=1&tamanhoPagina=10")

    def antes():
        inicio = time.process_time()
        for _ in range(vezes):
            pedido = urllib.request.Request(url, headers=pi.CABECALHOS_HTTP)
            with urllib.request.urlopen(pedido, timeout=30) as r:  # noqa: S310
                r.read()
        return (time.process_time() - inicio) / vezes

    def agora():
        pi._abrir(url, timeout=30)          # a primeira abre a conexão
        inicio = time.process_time()
        for _ in range(vezes):
            pi._abrir(url, timeout=30)
        return (time.process_time() - inicio) / vezes

    return {"cpu_ms_por_chamada_antes_urlopen": round(1000 * antes(), 2),
            "cpu_ms_por_chamada_agora_conexao_viva": round(1000 * agora(), 2)}


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--contratacoes", type=int, default=300)
    p.add_argument("--itens", type=int, default=10)
    p.add_argument("--rede", action="store_true")
    a = p.parse_args()
    pi._log = lambda evento: None  # o log por tarefa não entra na medida
    resultado = perfil_do_dia(a.contratacoes, a.itens)
    top = resultado.pop("top")
    resultado.update(custo_tls_local())
    if a.rede:
        resultado.update(custo_tls_rede())
    print(json.dumps(resultado, ensure_ascii=False, indent=1))
    print(top)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
