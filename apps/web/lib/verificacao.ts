import "server-only";

import { headers } from "next/headers";

import { baseDaApi } from "@/lib/api";

/** Resposta pública da API: só o que quem tem o documento na mão precisa. */
export type RelatorioVerificado = {
  codigo: string;
  situacao: "valido" | "substituido" | "revogado";
  tipo: string;
  formato: string;
  numero: number;
  versao: number;
  emitido_em: string;
  orgao: string;
  sha256: string;
  identificador: string;
  tamanho: number;
  substituido_em: string | null;
  revogado_em: string | null;
  download: boolean;
};

export type Consulta =
  | { estado: "encontrado"; relatorio: RelatorioVerificado }
  | { estado: "inexistente" | "indisponivel" | "limite" };

/**
 * Chamada SEM sessão às rotas públicas da API. O IP do visitante vai junto
 * porque o limite de consultas é da API, e para ela todo mundo chega pelo
 * mesmo servidor. Atrás do Caddy, o primeiro do X-Forwarded-For é o visitante.
 */
export async function chamarVerificacao(codigo: string, recurso: "" | "/arquivo" = ""): Promise<Response> {
  const visitante = ((await headers()).get("x-forwarded-for") ?? "").split(",")[0].trim();
  return fetch(`${baseDaApi()}/publico/v1/verificacao/${encodeURIComponent(codigo)}${recurso}`, {
    cache: "no-store",
    headers: { "X-Visitante": visitante },
    signal: AbortSignal.timeout(recurso ? 30_000 : 8_000),
  });
}

/** Só o 404 da API é "inexistente"; qualquer outra falha é "não consegui consultar". */
export async function consultarVerificacao(codigo: string): Promise<Consulta> {
  try {
    const r = await chamarVerificacao(codigo);
    if (r.ok) return { estado: "encontrado", relatorio: (await r.json()) as RelatorioVerificado };
    if (r.status === 429) return { estado: "limite" };
    if (r.status === 404 && ((await r.json()) as { code?: string }).code === "NOT_FOUND") return { estado: "inexistente" };
  } catch {
    /* rede, tempo esgotado ou resposta que não é da API */
  }
  return { estado: "indisponivel" };
}
