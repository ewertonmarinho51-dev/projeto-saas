import { defeitoDoPdf } from "@/components/proposta";
import { valorDigitado } from "@/components/valor-digitado";

/**
 * O formulário da proposta conferido no servidor do Next, igual para o portal
 * e para o registro manual. A API e o banco conferem tudo de novo.
 */
export type PrecoEnviado = {
  item_id: string;
  valor_unitario: string;
  unidade: string;
  valida_ate: string;
  marca: string;
  observacao: string;
};
type Lida = { erro: string } | { erro: null; itens: PrecoEnviado[]; anexo: { anexo_nome: string; anexo_base64: string } };

const UUID = /^[0-9a-f-]{36}$/i;
const DATA = /^\d{4}-\d{2}-\d{2}$/;

export const campo = (form: FormData, nome: string, maximo: number) => String(form.get(nome) ?? "").trim().slice(0, maximo);

export async function lerProposta(form: FormData): Promise<Lida> {
  const valida_ate = campo(form, "valida_ate", 10);
  if (!DATA.test(valida_ate)) return { erro: "Informe até quando a proposta vale." };
  let linhas: unknown;
  try {
    linhas = JSON.parse(String(form.get("itens") ?? "[]"));
  } catch {
    linhas = null;
  }
  if (!Array.isArray(linhas) || linhas.length > 300) return { erro: "Confira os itens e envie de novo." };
  const itens: PrecoEnviado[] = [];
  for (const bruta of linhas as unknown[]) {
    const linha = (bruta ?? {}) as Record<string, unknown>;
    const texto = (k: string, maximo: number) => (typeof linha[k] === "string" ? linha[k].trim().slice(0, maximo) : "");
    const valor = valorDigitado(texto("valor", 30));
    if (!UUID.test(texto("id", 36)) || !valor) {
      return { erro: `Não entendi o preço "${texto("valor", 30)}". Escreva com vírgula: 12,34.` };
    }
    itens.push({
      item_id: texto("id", 36),
      valor_unitario: valor,
      unidade: texto("unidade", 40),
      valida_ate,
      marca: texto("marca", 120),
      observacao: texto("observacao", 1000),
    });
  }
  if (itens.length === 0) return { erro: "Informe o preço de pelo menos um item." };
  const anexo = form.get("anexo");
  const arquivo = anexo instanceof File ? anexo : null;
  const defeito = defeitoDoPdf(arquivo);
  if (defeito || !arquivo) return { erro: defeito ?? "Anexe a proposta assinada em PDF." };
  return {
    erro: null,
    itens,
    anexo: {
      // A extensão fica no fim: o corte é no começo.
      anexo_nome: arquivo.name.slice(-120),
      anexo_base64: Buffer.from(await arquivo.arrayBuffer()).toString("base64"),
    },
  };
}
