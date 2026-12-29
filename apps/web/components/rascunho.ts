import type { Precos } from "./proposta";

/**
 * Rascunho do fornecedor, só neste navegador e só se ele pedir. Nunca leva o
 * segredo do convite nem o PDF: a chave sai do que o convite mostra, e
 * recuperar o rascunho exige abrir o convite de novo.
 */
export type DadosDaEmpresa = {
  cnpj: string;
  respondente: string;
  cargo: string;
  email: string;
  telefone: string;
  condicoes: string;
  valida_ate: string;
};
export type Rascunho = { empresa: DadosDaEmpresa; precos: Precos };
type Pedido = { fornecedor: string; expira_em: string; itens: { id: string }[] };

export const SEM_DADOS: DadosDaEmpresa = {
  cnpj: "",
  respondente: "",
  cargo: "",
  email: "",
  telefone: "",
  condicoes: "",
  valida_ate: "",
};
type Guarda = Pick<Storage, "getItem" | "setItem" | "removeItem">;

/** Só de tocar em `localStorage`, o navegador que o bloqueia lança. */
export function armazenamento(): Guarda | null {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

const chaveDo = (p: Pedido) => `govconect-cotacao:${p.fornecedor}:${p.expira_em}:${p.itens[0]?.id ?? ""}`;
const texto = (v: unknown, maximo: number) => (typeof v === "string" ? v.slice(0, maximo) : "");

/** Navegador que bloqueia o armazenamento não impede ninguém de responder. */
export function lerRascunho(guarda: Guarda | null, pedido: Pedido): Rascunho | null {
  try {
    const bruto = JSON.parse(guarda?.getItem(chaveDo(pedido)) ?? "null") as Record<string, Record<string, unknown>> | null;
    if (!bruto?.empresa || !bruto.precos) return null;
    const empresa = { ...SEM_DADOS };
    for (const k of Object.keys(empresa) as (keyof DadosDaEmpresa)[]) empresa[k] = texto(bruto.empresa[k], 1000);
    const precos: Precos = {};
    for (const { id } of pedido.itens) {
      const p = bruto.precos[id] as Record<string, unknown> | undefined;
      if (!p) continue;
      precos[id] = {
        valor: texto(p.valor, 30),
        marca: texto(p.marca, 120),
        observacao: texto(p.observacao, 1000),
        naoCotado: p.naoCotado === true,
      };
    }
    return { empresa, precos };
  } catch {
    return null;
  }
}

/** false: não deu para guardar (cota, modo privado). */
export function guardarRascunho(guarda: Guarda | null, pedido: Pedido, { empresa, precos }: Rascunho): boolean {
  if (!guarda) return false;
  try {
    guarda.setItem(chaveDo(pedido), JSON.stringify({ empresa, precos }));
    return true;
  } catch {
    return false;
  }
}

export function apagarRascunho(guarda: Guarda | null, pedido: Pedido): void {
  try {
    guarda?.removeItem(chaveDo(pedido));
  } catch {
    // Sem armazenamento não há o que apagar.
  }
}
