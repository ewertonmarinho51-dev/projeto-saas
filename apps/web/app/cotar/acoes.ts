"use server";

import { headers } from "next/headers";

import { valorDigitado } from "@/components/valor-digitado";
import { ErroDaApi } from "@/lib/api";
import { chamarSemConta } from "@/lib/cotacao-externa";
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
  itens: { id: string; numero: number | null; descricao: string; unidade: string; quantidade: string | null }[];
  protocolo: string;
  recebida_em: string;
};
export type Recibo = { estado: "recebido" | "respondido"; protocolo: string; recebida_em: string };
export type Retorno<T> = { dados: T; erro: null } | { dados: null; erro: string };

const SEGREDO = /^[A-Za-z0-9_-]{43}$/;
const UUID = /^[0-9a-f-]{36}$/i;
const LIMITE_DO_ANEXO = 5 * 1024 * 1024;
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
    if (e.status === 429) return "Muitas tentativas. Aguarde alguns minutos e tente de novo.";
    if (e.status === 413) return "O anexo passa de 5 MB.";
    if (e.codigo === "DOMAIN_RULE" && e.mensagem) return e.mensagem;
    if (e.status === 422) return "Confira os campos e envie de novo.";
  }
  return "Não foi possível concluir agora. Nada foi perdido: tente de novo em instantes.";
}

export async function abrirConvite(segredo: string): Promise<Retorno<ConviteAberto>> {
  if (typeof segredo !== "string" || !SEGREDO.test(segredo)) return { dados: null, erro: INDISPONIVEL };
  if (!(await podeTentar())) return { dados: null, erro: "Muitas tentativas. Aguarde alguns minutos e tente de novo." };
  try {
    return { dados: await chamarSemConta<ConviteAberto>("convite", { segredo }), erro: null };
  } catch (e) {
    return { dados: null, erro: mensagem(e) };
  }
}

export async function enviarResposta(form: FormData): Promise<Retorno<Recibo>> {
  const texto = (nome: string, maximo: number) => String(form.get(nome) ?? "").trim().slice(0, maximo);
  const segredo = texto("segredo", 60);
  if (!SEGREDO.test(segredo) || !UUID.test(texto("chave", 36))) return { dados: null, erro: INDISPONIVEL };
  if (!(await podeTentar())) return { dados: null, erro: "Muitas tentativas. Aguarde alguns minutos e tente de novo." };

  const itens = [];
  for (const [i, id] of form.getAll("item").map(String).slice(0, 300).entries()) {
    const digitado = texto(`valor_${id}`, 30);
    if (!digitado) continue;
    const valor = valorDigitado(digitado);
    if (!valor) {
      return { dados: null, erro: `Não entendi o preço "${digitado}" (linha ${i + 1}). Escreva com vírgula: 12,34.` };
    }
    itens.push({
      item_id: id,
      valor_unitario: valor,
      unidade: texto(`unidade_${id}`, 40),
      valida_ate: texto("valida_ate", 10),
      marca: texto(`marca_${id}`, 120),
      observacao: texto(`observacao_${id}`, 1000),
    });
  }
  if (itens.length === 0) return { dados: null, erro: "Informe o preço de pelo menos um item." };

  const anexo = form.get("anexo");
  const temAnexo = anexo instanceof File && anexo.size > 0;
  if (temAnexo && anexo.size > LIMITE_DO_ANEXO) return { dados: null, erro: "O anexo passa de 5 MB." };
  try {
    return {
      dados: await chamarSemConta<Recibo>("resposta", {
        segredo,
        chave: texto("chave", 36),
        cnpj: texto("cnpj", 20),
        respondente: texto("respondente", 200),
        itens,
        ...(temAnexo
          ? { anexo_nome: anexo.name.slice(-120), anexo_base64: Buffer.from(await anexo.arrayBuffer()).toString("base64") }
          : {}),
      }),
      erro: null,
    };
  } catch (e) {
    return { dados: null, erro: mensagem(e) };
  }
}
