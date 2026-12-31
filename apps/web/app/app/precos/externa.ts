"use server";

import { revalidatePath } from "next/cache";

import { chamarApi, ErroDaApi, type AssinaturaConferida } from "@/lib/api";
import { campo, lerProposta } from "@/lib/proposta-recebida";

/** Cotação externa, lado do servidor (0068): convidar, registrar, conferir e decidir cada preço. */
export type EstadoDoConvite = { erro: string | null; endereco: string | null };
export type EstadoDaDecisao = { erro: string | null };

const UUID = /^[0-9a-f-]{36}$/i;

function mensagem(e: unknown): string {
  if (e instanceof ErroDaApi) {
    if (["DOMAIN_RULE", "CONFLICT", "FORBIDDEN", "VERSION_CONFLICT"].includes(e.codigo) && e.mensagem) return e.mensagem;
    if (e.status === 413) return "O arquivo passa do limite.";
    if (e.status === 422) return "Confira os campos.";
    if (e.status === 401) return "Sua sessão expirou. Entre novamente.";
    if (e.status === 404) return "Não encontrado nesta pesquisa.";
  }
  return "Não foi possível concluir agora.";
}

export async function criarConvite(pesquisa: string, form: FormData): Promise<EstadoDoConvite> {
  if (!UUID.test(pesquisa)) return { erro: "Pesquisa inválida.", endereco: null };
  const itens = form.getAll("itens").map(String);
  if (itens.length === 0) return { erro: "Escolha pelo menos um item.", endereco: null };
  if (itens.length > 300) return { erro: "Cada convite leva até 300 itens. Divida em dois.", endereco: null };
  // Da configuração, nunca do cabeçalho Host (ver `pedirRecuperacao`).
  const origem = process.env.GOVCONECT_SITE_URL?.replace(/\/+$/, "");
  if (!origem) return { erro: "Endereço público não configurado neste ambiente.", endereco: null };
  try {
    const { dados } = await chamarApi<{ segredo: string }>(`/precos/pesquisas/${pesquisa}/convites`, {
      metodo: "POST",
      corpo: {
        fornecedor: campo(form, "fornecedor", 200),
        cnpj: campo(form, "cnpj", 20),
        solicitacao: campo(form, "solicitacao", 300),
        justificativa: campo(form, "justificativa", 2000),
        prazo_dias: campo(form, "prazo_dias", 3),
        itens,
      },
    });
    revalidatePath(`/app/precos/${pesquisa}`, "layout");
    return { erro: null, endereco: `${origem}/cotar#${dados.segredo}` };
  } catch (e) {
    return { erro: mensagem(e), endereco: null };
  }
}

async function ato(pesquisa: string, id: string, caminho: string, corpo: unknown): Promise<EstadoDaDecisao> {
  if (!UUID.test(pesquisa) || !UUID.test(id)) return { erro: "Requisição inválida." };
  try {
    await chamarApi(caminho, { metodo: "POST", corpo });
  } catch (e) {
    revalidatePath(`/app/precos/${pesquisa}`, "layout");
    return { erro: mensagem(e) };
  }
  revalidatePath(`/app/precos/${pesquisa}`, "layout");
  return { erro: null };
}

/** A observação é opcional (decisão de Ewerton): a decisão fica registrada com ou sem ela. */
export async function decidirPreco(pesquisa: string, preco: string, decisao: "aceita" | "recusada", motivo = "") {
  return ato(pesquisa, preco, `/precos/respostas-itens/${preco}/decisao`, { decisao, ...(motivo ? { motivo } : {}) });
}

export async function cancelarConvite(pesquisa: string, convite: string, motivo: string) {
  return ato(pesquisa, convite, `/precos/convites/${convite}/revogacao`, { motivo });
}

/** O que a pessoa viu no PDF. O sistema não valida certificado de assinatura. */
export async function conferirProposta(pesquisa: string, resposta: string, assinatura: AssinaturaConferida, observacao: string) {
  return ato(pesquisa, resposta, `/precos/respostas/${resposta}/conferencia`, {
    assinatura,
    precos_conferem: true,
    avisos_vistos: true,
    observacao,
  });
}

export type EstadoDoRegistro = { erro: string | null; convite?: string; duplicada?: boolean };

/** Proposta que chegou por e-mail, ofício ou protocolo: mesma exigência de PDF, entra pendente. */
export async function registrarCotacao(pesquisa: string, form: FormData): Promise<EstadoDoRegistro> {
  if (!UUID.test(pesquisa) || !UUID.test(campo(form, "chave", 36))) return { erro: "Requisição inválida." };
  const proposta = await lerProposta(form);
  if (proposta.erro !== null) return { erro: proposta.erro };
  try {
    const { dados } = await chamarApi<{ estado: "registrada" | "duplicada"; convite_id: string }>(
      `/precos/pesquisas/${pesquisa}/cotacoes-manuais`,
      {
        metodo: "POST",
        corpo: {
          chave: campo(form, "chave", 36),
          fornecedor: campo(form, "fornecedor", 200),
          cnpj: campo(form, "cnpj", 20),
          meio: campo(form, "meio", 20),
          referencia: campo(form, "referencia", 250),
          justificativa: campo(form, "justificativa", 2000),
          data: campo(form, "data", 10),
          respondente: campo(form, "respondente", 200),
          cargo: campo(form, "cargo", 120),
          email: campo(form, "email", 200),
          telefone: campo(form, "telefone", 40),
          condicoes: campo(form, "condicoes", 1000),
          itens: proposta.itens,
          ...proposta.anexo,
        },
        tempoMs: 30_000,
      },
    );
    revalidatePath(`/app/precos/${pesquisa}`, "layout");
    return { erro: null, convite: dados.convite_id, duplicada: dados.estado === "duplicada" };
  } catch (e) {
    return { erro: mensagem(e) };
  }
}
