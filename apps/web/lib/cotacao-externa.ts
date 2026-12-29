import "server-only";

import { ErroDaApi } from "@/lib/api";

/**
 * A única conversa com a API SEM sessão: o fornecedor com o segredo do
 * convite (0068). Quatro caminhos, e só eles. O segredo vai no corpo.
 */
async function pedir(caminho: "convite" | "resposta" | "planilha" | "planilha/leitura", corpo: unknown): Promise<Response> {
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
  if (resposta.ok) return resposta;
  const dados = (await resposta.json().catch(() => ({}))) as { code?: string; message?: string };
  throw new ErroDaApi(resposta.status, dados.code ?? "ERRO", "", String(dados.message ?? "").slice(0, 300));
}

export async function chamarSemConta<T>(caminho: "convite" | "resposta" | "planilha/leitura", corpo: unknown): Promise<T> {
  return (await (await pedir(caminho, corpo)).json()) as T;
}

/** O modelo XLSX em base64: volta por server action, sem o segredo em endereço nenhum. */
export async function baixarPlanilhaSemConta(segredo: string): Promise<string> {
  return Buffer.from(await (await pedir("planilha", { segredo })).arrayBuffer()).toString("base64");
}
