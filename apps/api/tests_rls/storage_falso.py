"""
Storage FALSO, em memória, só para a pilha descartável.

    STORAGE_FALSO_CHAVE=<chave> python tests_rls/storage_falso.py --porta 9100

Não é o Supabase Storage e não prova nada sobre ele: imita o pedaço do
contrato que `src/precos/verificacao.py` usa (gravar uma vez, ler, recusar
quem não tem a chave de servidor), inclusive a forma do erro de duplicado, que
no serviço verdadeiro é HTTP 400 com `statusCode` "409" no corpo.
"""

from __future__ import annotations

import argparse
import http.server
import json
import os
import socketserver
import threading

PREFIXO = "/object/relatorios-emitidos/"
OBJETOS: dict[str, tuple[str, bytes]] = {}
TRAVA = threading.Lock()


class Storage(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, formato, *args):  # noqa: D102
        pass

    def _responder(self, status: int, corpo: bytes, tipo: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    def _erro(self, codigo: str, nome: str) -> None:
        self._responder(400, json.dumps({"statusCode": codigo, "error": nome}).encode())

    def _caminho(self) -> str | None:
        """None: já respondeu com a recusa."""
        if self.headers.get("Authorization") != f"Bearer {os.environ['STORAGE_FALSO_CHAVE']}":
            self._erro("403", "Unauthorized")
        elif not self.path.startswith(PREFIXO):
            self._erro("404", "Bucket not found")
        else:
            return self.path[len(PREFIXO):]
        return None

    def do_POST(self):  # noqa: N802
        corpo = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if (caminho := self._caminho()) is None:
            return
        with TRAVA:
            novo = caminho not in OBJETOS
            if novo:
                OBJETOS[caminho] = (self.headers.get("Content-Type") or "", corpo)
        if novo:
            self._responder(200, json.dumps({"Key": caminho}).encode())
        else:
            self._erro("409", "Duplicate")

    def do_GET(self):  # noqa: N802
        if (caminho := self._caminho()) is None:
            return
        if caminho in OBJETOS:
            tipo, corpo = OBJETOS[caminho]
            self._responder(200, corpo, tipo)
        else:
            self._erro("404", "not_found")


class Servidor(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


if __name__ == "__main__":
    argumentos = argparse.ArgumentParser()
    argumentos.add_argument("--porta", type=int, required=True)
    with Servidor(("127.0.0.1", argumentos.parse_args().porta), Storage) as servidor:
        servidor.serve_forever()
