import { NextResponse } from "next/server";

import { baixarDaApi, ErroDaApi } from "@/lib/api";

const UUID = /^[0-9a-f-]{36}$/i;
// Os tipos que `conferir_anexo` devolve. Sempre como download, nunca na página.
const TIPOS = new Set(["application/pdf", "image/png", "image/jpeg"]);
const SEM_CACHE = { "Cache-Control": "private, no-store" };

/** Proposta anexada pelo fornecedor; a API confere quem pede e o arquivo. */
export async function GET(_: Request, { params }: { params: Promise<{ respostaId: string }> }) {
  const { respostaId } = await params;
  if (!UUID.test(respostaId)) return NextResponse.json({ code: "NOT_FOUND" }, { status: 404, headers: SEM_CACHE });
  let resposta: Response;
  try {
    resposta = await baixarDaApi(`/precos/respostas/${respostaId}/anexo`);
  } catch (e) {
    return NextResponse.json({ code: "UNAVAILABLE" }, { status: e instanceof ErroDaApi ? e.status : 503, headers: SEM_CACHE });
  }
  const tipo = (resposta.headers.get("content-type") ?? "").split(";")[0].trim();
  if (!resposta.ok || !TIPOS.has(tipo)) {
    return NextResponse.json({ code: "ERRO" }, { status: resposta.ok ? 502 : resposta.status, headers: SEM_CACHE });
  }
  return new Response(resposta.body, {
    headers: {
      ...SEM_CACHE,
      "Content-Type": tipo,
      "Content-Disposition": resposta.headers.get("content-disposition") ?? "attachment",
      "X-Content-Type-Options": "nosniff",
    },
  });
}
