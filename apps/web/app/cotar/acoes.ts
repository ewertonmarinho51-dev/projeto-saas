"use server";

import { headers } from "next/headers";

import type { ItemPedido } from "@/components/proposta";
import { ErroDaApi } from "@/lib/api";
import { baixarPlanilhaSemConta, chamarSemConta } from "@/lib/cotacao-externa";
import { campo, lerProposta } from "@/lib/proposta-recebida";
import { LimiteDeTentativas } from "@/lib/seguranca";

/**
 * O fornecedor não tem conta: o que o identifica é o segredo do convite, que
 * chega no fragmento do endereço (`/cotar#…`) — parte que o navegador não
 * manda em requisição nenhuma e, por isso, não entra em log de acesso.
 */
export type ConviteAberto = {
  estado: "aberto" | "respondido";
  orgao: string;
  fornecedor: string;
  solicitacao: string;
  expira_em: string;
  itens: ItemPedido[];
  protocolo: string;
  recebida_em: string;
};
export type Recibo = { estado: "recebido" | "respondido"; protocolo: string; recebida_em: string };
export type PlanilhaLida = {
  precos: { item_id: string; valor_unitario: string }[];
  nao_cotados: string[];
  erros: { linha: number; numero: number | null; item_id: string | null; mensagem: string }[];
};
export type Retorno<T> = { dados: T; erro: null } | { dados: null; erro: string };

const SEGREDO = /^[A-Za-z0-9_-]{43}$/;
const UUID = /^[0-9a-f-]{36}$/i;
const LIMITE_DA_PLANILHA = 1024 * 1024;
const MUITAS = "Muitas tentativas. Aguarde alguns minutos e tente de novo.";
const INDISPONIVEL = "Convite inexistente, vencido ou cancelado. Fale com o órgão que o enviou.";

// Por IP, antes de qualquer ida à API. Processo único (ADR-007).
const limite = new LimiteDeTentativas(30, 10 * 60_000);

async function podeTentar(): Promise<boolean> {
  const h = await headers();
  return limite.consumir((h.get("x-forwarded-for") ?? "").split(",")[0].trim() || "local");
}

function mensagem(e: unknown): string {
  if (e instanceof ErroDaApi) {
    if (e.status === 404) return INDISPONIVEL;
    if (e.status === 429) return MUITAS;
    if (e.status === 413) return "O arquivo passa do limite.";
    if (e.codigo === "DOMAIN_RULE" && e.mensagem) return e.mensagem;
    if (e.status === 422) return "Confira os campos e envie de novo.";
  }
  return "Não foi possível concluir agora. Nada foi perdido: tente de novo em instantes.";
}

export async function abrirConvite(segredo: string): Promise<Retorno<ConviteAberto>> {
  if (typeof segredo !== "string" || !SEGREDO.test(segredo)) return { dados: null, erro: INDISPONIVEL };
  if (!(await podeTentar())) return { dados: null, erro: MUITAS };
  try {
    return { dados: await chamarSemConta<ConviteAberto>("convite", { segredo }), erro: null };
  } catch (e) {
    return { dados: null, erro: mensagem(e) };
  }
}

export async function baixarPlanilha(segredo: string): Promise<Retorno<string>> {
  if (typeof segredo !== "string" || !SEGREDO.test(segredo)) return { dados: null, erro: INDISPONIVEL };
  if (!(await podeTentar())) return { dados: null, erro: MUITAS };
  try {
    return { dados: await baixarPlanilhaSemConta(segredo), erro: null };
  } catch (e) {
    return { dados: null, erro: mensagem(e) };
  }
}

/** Prévia da planilha preenchida: lê e confere, não grava nada. */
export async function lerPlanilha(form: FormData): Promise<Retorno<PlanilhaLida>> {
  const segredo = campo(form, "segredo", 60);
  if (!SEGREDO.test(segredo)) return { dados: null, erro: INDISPONIVEL };
  const planilha = form.get("planilha");
  if (!(planilha instanceof File) || planilha.size === 0) return { dados: null, erro: "Escolha a planilha preenchida." };
  if (!/\.xlsx$/i.test(planilha.name)) return { dados: null, erro: "Use o modelo em XLSX baixado desta página." };
  if (planilha.size > LIMITE_DA_PLANILHA) return { dados: null, erro: "A planilha passa de 1 MB." };
  if (!(await podeTentar())) return { dados: null, erro: MUITAS };
  try {
    const planilha_base64 = Buffer.from(await planilha.arrayBuffer()).toString("base64");
    return { dados: await chamarSemConta<PlanilhaLida>("planilha/leitura", { segredo, planilha_base64 }), erro: null };
  } catch (e) {
    return { dados: null, erro: mensagem(e) };
  }
}

export async function enviarResposta(form: FormData): Promise<Retorno<Recibo>> {
  const segredo = campo(form, "segredo", 60);
  const chave = campo(form, "chave", 36);
  if (!SEGREDO.test(segredo) || !UUID.test(chave)) return { dados: null, erro: INDISPONIVEL };
  if (form.get("confirmado") !== "1") return { dados: null, erro: "Confirme que a proposta representa a empresa." };
  const proposta = await lerProposta(form);
  if (proposta.erro !== null) return { dados: null, erro: proposta.erro };
  if (!(await podeTentar())) return { dados: null, erro: MUITAS };
  try {
    return {
      dados: await chamarSemConta<Recibo>("resposta", {
        segredo,
        chave,
        cnpj: campo(form, "cnpj", 20),
        respondente: campo(form, "respondente", 200),
        cargo: campo(form, "cargo", 120),
        email: campo(form, "email", 200),
        telefone: campo(form, "telefone", 40),
        condicoes: campo(form, "condicoes", 1000),
        confirmado: true,
        itens: proposta.itens,
        ...proposta.anexo,
      }),
      erro: null,
    };
  } catch (e) {
    return { dados: null, erro: mensagem(e) };
  }
}
