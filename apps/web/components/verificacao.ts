/** Rótulos e formatos da verificação de relatórios, comuns ao site e ao app. */
import type { BadgeVariant, IconName } from "@/design-system";

export const TIPO_DE_RELATORIO: Record<string, string> = {
  cotacao: "Relatório resumido da pesquisa de preços",
  resumido: "Relatório resumido da pesquisa de preços",
  completo: "Relatório completo da pesquisa de preços",
  analitico: "Memória analítica da pesquisa de preços",
  analitico_integral: "Relatório analítico integral da pesquisa de preços",
  pacote: "Pacote de relatórios da pesquisa de preços",
};

export const SITUACAO: Record<string, { rotulo: string; variante: BadgeVariant; icone: IconName }> = {
  valido: { rotulo: "Válido", variante: "success", icone: "seal-check" },
  substituido: { rotulo: "Substituído", variante: "warning", icone: "arrows-clockwise" },
  revogado: { rotulo: "Revogado", variante: "error", icone: "prohibit" },
};

const MOMENTO = new Intl.DateTimeFormat("pt-BR", { dateStyle: "short", timeStyle: "short", timeZone: "America/Sao_Paulo" });

/** Carimbo do servidor para "24/12/2026, 00:15", no horário de Brasília. */
export function momento(valor: string | null): string {
  const d = new Date(valor ?? "");
  return valor && !Number.isNaN(d.getTime()) ? MOMENTO.format(d) : "";
}

export function tamanhoLegivel(bytes: number): string {
  return bytes < 1024 * 1024
    ? `${Math.max(1, Math.round(bytes / 1024))} KB`
    : `${(bytes / 1024 / 1024).toFixed(1).replace(".", ",")} MB`;
}

/** SHA-256 em grupos de 8, para comparar a olho e quebrar linha no celular. */
export function hashLegivel(hash: string): string {
  return hash.match(/.{1,8}/g)?.join(" ") ?? "";
}

/** Maior arquivo que o sistema registra (`LIMITE_BYTES` no domínio). */
export const LIMITE_DO_ARQUIVO = 50 * 1024 * 1024;

/** SHA-256 em hexadecimal, calculado aqui mesmo: o conteúdo não vai a lugar nenhum. */
export async function sha256Hex(dados: ArrayBuffer): Promise<string> {
  const resumo = await crypto.subtle.digest("SHA-256", dados);
  return Array.from(new Uint8Array(resumo), (b) => b.toString(16).padStart(2, "0")).join("");
}

/**
 * O que a pessoa digitou, pronto para o endereço. Só tira o que não é letra,
 * número ou hífen; quem decide se é um código é a API. Vazio: nada digitado.
 */
export function codigoParaEndereco(valor: unknown): string {
  return typeof valor === "string" ? valor.replace(/[^0-9A-Za-z-]/g, "").slice(0, 40).toUpperCase() : "";
}
