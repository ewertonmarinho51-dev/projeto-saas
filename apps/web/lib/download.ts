import "server-only";

import { NextResponse } from "next/server";

// Os mesmos tipos que a API serve (lista fechada em `artefatos.py`).
const TIPOS = new Set([
  "application/pdf",
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  "application/zip",
]);

const SEM_CACHE = { "Cache-Control": "private, no-store", "X-Robots-Tag": "noindex" };

export function recusarDownload(code: string, status: number) {
  return NextResponse.json({ code }, { status, headers: SEM_CACHE });
}

/** Repassa o arquivo da API sem ler o corpo; tipo fora da lista vira erro, não download. */
export async function repassarArquivo(resposta: Response) {
  const tipo = (resposta.headers.get("content-type") ?? "").split(";")[0].trim();
  if (!resposta.ok || !TIPOS.has(tipo)) {
    const corpo = (await resposta.json().catch(() => ({}))) as { code?: string };
    return recusarDownload(corpo.code ?? "ERRO", resposta.ok ? 502 : resposta.status);
  }
  return new Response(resposta.body, {
    status: 200,
    headers: {
      ...SEM_CACHE,
      "Content-Type": tipo,
      "Content-Disposition": resposta.headers.get("content-disposition") ?? "attachment",
      "X-Content-Type-Options": "nosniff",
    },
  });
}
