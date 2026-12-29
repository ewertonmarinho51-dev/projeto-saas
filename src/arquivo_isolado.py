"""
Leitura de arquivo recebido num processo FILHO, com teto de memória, de
CPU e de tempo — e sem segredo nenhum no ambiente.

Por quê: openpyxl, pypdf e PyMuPDF interpretam dados hostis. Dentro da
API, um arquivo que trave ou estoure a memória leva junto todos os
usuários; no filho, leva só a si mesmo. O filho nasce com o ambiente
limpo (as chaves do Supabase e da OpenAI não estão lá), não grava em
disco, não abre outro processo e devolve JSON — nunca pickle, que
executaria o que um filho comprometido escrevesse.

Limites de `resource` só existem em Unix (produção e CI). No Windows,
onde se desenvolve, valem o tempo máximo e as barreiras de conteúdo.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path

from .arquivo_seguro import ArquivoRecusado

_log = logging.getLogger(__name__)

TEMPO_S = 45
CPU_S = 40
MEMORIA = 512 * 1024 * 1024
_RAIZ = str(Path(__file__).resolve().parent.parent)
# A API tem 768 MB: dois filhos por vez é o que cabe.
# O interpretador de base, e não o lançador do venv: no Windows o lançador
# abre OUTRO processo, e matar o primeiro deixaria o segundo rodando.
_PYTHON = getattr(sys, "_base_executable", None) or sys.executable
_vagas = threading.BoundedSemaphore(2)
_HERDADAS = ("PATH", "LANG", "LC_ALL", "SYSTEMROOT", "SystemRoot", "TEMP", "TMP")


def executar(operacao: str, dados: bytes, *argumentos: str):
    """
    Roda `operacao` (chave de `_OPERACOES`) no filho. `ArquivoRecusado`
    para tudo o que for culpa do arquivo, com mensagem segura.
    """
    if not _vagas.acquire(timeout=TEMPO_S):
        raise ArquivoRecusado("Há muitos arquivos em leitura agora. Tente de novo em instantes.")
    try:
        ambiente = {k: os.environ[k] for k in _HERDADAS if k in os.environ}
        codigo = (f"import sys; sys.path[:0] = {[_RAIZ, *_pacotes()]!r}; "
                  "from src.arquivo_isolado import _filho; _filho()")
        try:
            feito = subprocess.run(
                [_PYTHON, "-I", "-c", codigo, operacao, *argumentos],
                input=dados, capture_output=True, timeout=TEMPO_S,
                env=ambiente, cwd=_RAIZ, check=False)
        except subprocess.TimeoutExpired:
            raise ArquivoRecusado("O arquivo demorou demais para abrir e foi recusado.") from None
    finally:
        _vagas.release()
    try:
        resposta = json.loads(feito.stdout, object_hook=_voltar)
    except ValueError:
        # Morto pelo teto de memória ou de CPU, ou derrubado pela biblioteca.
        # Só o código de saída: a mensagem da biblioteca pode citar o arquivo.
        _log.warning("leitor_de_arquivo_morreu operacao=%s saida=%s", operacao, feito.returncode)
        raise ArquivoRecusado("O arquivo exige recursos demais para abrir e foi recusado.") from None
    if "recusa" in resposta:
        raise ArquivoRecusado(str(resposta["recusa"]))
    return resposta["valor"]


def _pacotes() -> list[str]:
    """Os `site-packages` deste processo: `-I` ignora PYTHONPATH."""
    return [p for p in sys.path if p.endswith(("site-packages", "dist-packages"))]


def _codificar(valor):
    if isinstance(valor, dt.datetime):
        return {"~datetime": valor.isoformat()}
    if isinstance(valor, dt.date):
        return {"~date": valor.isoformat()}
    if isinstance(valor, dt.time):
        return {"~time": valor.isoformat()}
    if isinstance(valor, dt.timedelta):
        return {"~delta": valor.total_seconds()}
    if isinstance(valor, bytes):
        return {"~bytes": base64.b64encode(valor).decode()}
    return str(valor)


def _voltar(objeto: dict):
    if len(objeto) == 1:
        (chave, valor), = objeto.items()
        if chave == "~datetime":
            return dt.datetime.fromisoformat(valor)
        if chave == "~date":
            return dt.date.fromisoformat(valor)
        if chave == "~time":
            return dt.time.fromisoformat(valor)
        if chave == "~delta":
            return dt.timedelta(seconds=valor)
        if chave == "~bytes":
            return base64.b64decode(valor)
    return objeto


# ---------------------------------------------------------------------------
# Do lado do filho
# ---------------------------------------------------------------------------
def _limitar() -> None:
    try:
        import resource
    except ImportError:            # Windows
        return
    resource.setrlimit(resource.RLIMIT_AS, (MEMORIA, MEMORIA))
    resource.setrlimit(resource.RLIMIT_CPU, (CPU_S, CPU_S))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_NPROC, (0, 0))


def _sem_numpy() -> None:
    """O openpyxl importa o numpy se ele existir, e o numpy abre threads na
    carga: com os tetos ligados, derruba o filho. Nada aqui precisa dele."""
    sys.modules["numpy"] = None


def _filho() -> None:
    _sem_numpy()
    from . import arquivo_seguro as seguro

    def proposta(funcao: str):
        from . import proposta_fornecedor
        return getattr(proposta_fornecedor, funcao)

    operacoes = {
        "abas": seguro.ler_abas,
        "pdf": seguro.ler_texto_pdf,
        "docx": seguro.ler_texto_docx,
        "paginas": seguro.ler_paginas_pdf,
        "modelo": lambda d: seguro.primeira_pagina(d, int(sys.argv[2])),
        "anexo": lambda d: seguro.conferir_anexo(sys.argv[2], d),
        "planilha_da_proposta": lambda d: proposta("ler_planilha")(d),
        "anexar_propostas": lambda d: proposta("compilar")(d),
    }
    # As bibliotecas às vezes escrevem no stdout; a resposta tem canal próprio.
    saida = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    dados = sys.stdin.buffer.read()
    _limitar()
    try:
        resposta = {"valor": operacoes[sys.argv[1]](dados)}
    except seguro.ArquivoRecusado as erro:
        resposta = {"recusa": str(erro)}
    except MemoryError:
        resposta = {"recusa": "O arquivo exige recursos demais para abrir e foi recusado."}
    except Exception:  # noqa: BLE001 — arquivo que a biblioteca não lê
        resposta = {"recusa": "Não foi possível ler o arquivo. Ele pode estar corrompido "
                              "ou protegido por senha."}
    saida.write(json.dumps(resposta, default=_codificar).encode())
    saida.flush()
    os._exit(0)
