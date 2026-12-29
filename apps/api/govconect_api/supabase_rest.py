"""
Cliente do PostgREST que SÓ fala com o JWT do usuário.

Não existe, neste arquivo, caminho para a chave de servidor. É a
diferença que importa em relação a `src/db.py::_cliente()`, que carrega
a credencial secreta e atravessa o RLS: lá a contenção de tenant é um
`.eq("tenant_id", …)` escrito à mão em cada consulta (achado P0 de
24/09); aqui quem decide é a política da 0020, avaliada pelo Postgres
para o dono do token.

`apikey` leva a chave PUBLICÁVEL, que identifica o projeto e não dá
acesso a nada sozinha; `Authorization` leva o token do usuário.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from decimal import Decimal

import httpx

from .erros import ErroApi

_log = logging.getLogger("govconect_api")

# Curto de propósito. Requisição de usuário que espera 30 s pelo banco
# segura a thread, e trinta delas param a API inteira.
TIMEOUT = httpx.Timeout(5.0, connect=3.0)

# A conexão fica aberta entre cliques: o padrão do httpx a fecha em 5 s, e cada
# clique depois disso pagaria o aperto de mão TLS até o Supabase de novo.
LIMITES = httpx.Limits(max_connections=100, max_keepalive_connections=20,
                       keepalive_expiry=120)


FUNCOES_SEM_CONTA = frozenset({"cotacao_externa_abrir", "cotacao_externa_responder"})


@dataclass
class RespostaRest:
    status: int
    dados: object
    cabecalhos: httpx.Headers

    @property
    def codigo_pg(self) -> str:
        return self.dados.get("code", "") if isinstance(self.dados, dict) else ""


class ClienteRest:
    def __init__(self, supabase_url: str, chave_publica: str,
                 transporte: httpx.BaseTransport | None = None) -> None:
        self._base = f"{supabase_url}/rest/v1"
        self._http = httpx.Client(timeout=TIMEOUT, transport=transporte, limits=LIMITES,
                                  follow_redirects=False)
        self._chave_publica = chave_publica

    def requisitar(self, token: str, metodo: str, tabela: str, *,
                   params: dict | list | None = None, corpo=None,
                   prefer: str | None = None,
                   decimal: bool = False) -> RespostaRest:
        if not token:
            # Defesa em profundidade: a guarda já barrou sem token, mas este
            # cliente não pode virar anônimo por um chamador descuidado.
            raise ErroApi(401, "UNAUTHENTICATED",
                          "Sessão ausente, expirada ou inválida")
        cabecalhos = {"apikey": self._chave_publica,
                      "Authorization": f"Bearer {token}",
                      "Accept": "application/json"}
        if prefer:
            cabecalhos["Prefer"] = prefer
        return self._enviar(cabecalhos, metodo, tabela, params, corpo, decimal)

    def chamar_sem_conta(self, funcao: str, corpo: dict) -> RespostaRest:
        """As duas funções que a 0068 abre ao fornecedor, por NOME: qualquer
        outra é erro de programação, não requisição."""
        if funcao not in FUNCOES_SEM_CONTA:
            raise ValueError(f"função não aberta ao público: {funcao}")
        return self._enviar({"apikey": self._chave_publica, "Accept": "application/json"},
                            "POST", f"rpc/{funcao}", None, corpo, False)

    def _enviar(self, cabecalhos: dict, metodo: str, tabela: str, params, corpo,
                decimal: bool) -> RespostaRest:
        try:
            r = self._http.request(metodo, f"{self._base}/{tabela}",
                                   params=params, json=corpo,
                                   headers=cabecalhos)
        except httpx.HTTPError as exc:
            _log.warning("supabase_indisponivel tipo=%s", type(exc).__name__)
            raise ErroApi(503, "DATABASE_UNAVAILABLE",
                          "Banco de dados indisponível") from None
        try:
            # `decimal=True` (dinheiro, quantidade): o PostgREST manda
            # `numeric` como número JSON, e o `json` padrão o leria como
            # float — 0,1 virando 0,1000000000000000055 antes de qualquer
            # conta. Lido como Decimal, chega exatamente como está no banco.
            #
            # Opcional, e não padrão, por causa de quem DEVOLVE o que leu:
            # o PATCH de processos regrava `dados` (jsonb), e Decimal não é
            # serializável pelo httpx. Lá o número faz ida e volta em float,
            # cuja representação curta reproduz o mesmo texto.
            dados = (json.loads(r.content, parse_float=Decimal if decimal else float)
                     if r.content else None)
        except ValueError:
            dados = None
        resposta = RespostaRest(r.status_code, dados, r.headers)
        if r.status_code in (401, 403) and resposta.codigo_pg in (
                "PGRST301", "PGRST302", "PGRST303"):
            # Token que o PostgREST recusou (vencido no caminho, assinatura
            # rotacionada). A API já tinha verificado; aqui só não piora.
            raise ErroApi(401, "UNAUTHENTICATED",
                          "Sessão ausente, expirada ou inválida",
                          {"WWW-Authenticate": "Bearer"})
        if r.status_code >= 500:
            _log.warning("supabase_erro status=%s codigo=%s", r.status_code,
                         resposta.codigo_pg)
            raise ErroApi(503, "DATABASE_UNAVAILABLE",
                          "Banco de dados indisponível")
        return resposta

    def fechar(self) -> None:
        self._http.close()
