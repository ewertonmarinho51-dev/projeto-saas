"use server";

import { revalidatePath } from "next/cache";

import { chamarApi, ErroDaApi } from "@/lib/api";

/** Cotação externa, lado do servidor (0068): convidar, cancelar e decidir cada preço. */
export type EstadoDoConvite = { erro: string | null; endereco: string | null };
export type EstadoDaDecisao = { erro: string | null };

const UUID = /^[0-9a-f-]{36}$/i;

function mensagem(e: unknown): string {
  if (e instanceof ErroDaApi) {
    if (["DOMAIN_RULE", "CONFLICT", "FORBIDDEN", "VERSION_CONFLICT"].includes(e.codigo) && e.mensagem) return e.mensagem;
    if (e.status === 422) return "Confira os campos.";
    if (e.status === 401) return "Sua sessão expirou. Entre novamente.";
    if (e.status === 404) return "Não encontrado nesta pesquisa.";
  }
  return "Não foi possível concluir agora.";
}

export async function criarConvite(pesquisa: string, form: FormData): Promise<EstadoDoConvite> {
  if (!UUID.test(pesquisa)) return { erro: "Pesquisa inválida.", endereco: null };
  const texto = (nome: string, maximo: number) => String(form.get(nome) ?? "").trim().slice(0, maximo);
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
        fornecedor: texto("fornecedor", 200),
        cnpj: texto("cnpj", 20),
        solicitacao: texto("solicitacao", 300),
        justificativa: texto("justificativa", 2000),
        prazo_dias: texto("prazo_dias", 3),
        itens,
      },
    });
    revalidatePath(`/app/precos/${pesquisa}`);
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
    revalidatePath(`/app/precos/${pesquisa}`);
    return { erro: mensagem(e) };
  }
  revalidatePath(`/app/precos/${pesquisa}`);
  return { erro: null };
}

export async function decidirPreco(pesquisa: string, preco: string, decisao: "aceita" | "recusada", motivo: string) {
  return ato(pesquisa, preco, `/precos/respostas-itens/${preco}/decisao`, { decisao, motivo });
}

export async function cancelarConvite(pesquisa: string, convite: string, motivo: string) {
  return ato(pesquisa, convite, `/precos/convites/${convite}/revogacao`, { motivo });
}
