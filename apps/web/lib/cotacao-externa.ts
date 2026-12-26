import "server-only";

import { ErroDaApi } from "@/lib/api";

/**
 * A única conversa com a API SEM sessão: o fornecedor com o segredo do
 * convite (0068). Dois caminhos, e só eles. O segredo vai no corpo.
 */
export async function chamarSemConta<T>(caminho: "convite" | "resposta", corpo: unknown): Promise<T> {
  const base = process.env.GOVCONECT_API_URL;
  if (!base) throw new ErroDaApi(503, "API_NAO_CONFIGURADA", "");
  let resposta: Response;
  try {
    resposta = await fetch(`${base.replace(/\/$/, "")}/api/v1/cotacao-externa/${caminho}`, {
      method: "POST",
      cache: "no-store",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(corpo),
      signal: AbortSignal.timeout(30_000),
    });
  } catch {
    throw new ErroDaApi(503, "API_INDISPONIVEL", "");
  }
  const dados = (await resposta.json().catch(() => ({}))) as T & { code?: string; message?: string };
  if (!resposta.ok) throw new ErroDaApi(resposta.status, dados.code ?? "ERRO", "", String(dados.message ?? "").slice(0, 300));
  return dados;
}
