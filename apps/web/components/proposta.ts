import { valorDigitado } from "./valor-digitado";

/**
 * A proposta de um fornecedor enquanto é digitada: pelo próprio (portal) ou
 * pelo servidor (cotação recebida por e-mail ou ofício). Conta com inteiros
 * (BigInt): preço não passa por `Number`. O total daqui é só conferência
 * visual; o que vale é o que a API calcula.
 */
export type ItemPedido = { id: string; numero: number | null; descricao: string; unidade: string; quantidade: string | null };
export type PrecoDigitado = { valor: string; marca: string; observacao: string; naoCotado: boolean };
export type Precos = Record<string, PrecoDigitado>;

export const VAZIO: PrecoDigitado = { valor: "", marca: "", observacao: "", naoCotado: false };
export const FORMATO_DO_PRECO = "Escreva com vírgula: 12,34.";
export const LIMITE_DO_PDF = 5 * 1024 * 1024;

const inteiro = (decimal: string): [bigint, number] => {
  const [a, b = ""] = decimal.split(".");
  return [BigInt(a + b), b.length];
};
const emCentavos = (centavos: bigint) => {
  const t = centavos.toString().padStart(3, "0");
  return `${t.slice(0, -2)}.${t.slice(-2)}`;
};

/** Preço × quantidade em centavos, meio centavo para cima (como a API). */
function centavos(valor: string, quantidade: string): bigint {
  const [v, casasV] = inteiro(valor);
  const [q, casasQ] = inteiro(quantidade);
  const casas = casasV + casasQ;
  const produto = v * q;
  if (casas <= 2) return produto * 10n ** BigInt(2 - casas);
  const divisor = 10n ** BigInt(casas - 2);
  return (produto + divisor / 2n) / divisor;
}

/** O total da linha, ou null sem preço válido ou sem quantidade no pedido. */
export function totalDoItem(item: ItemPedido, preco: PrecoDigitado | undefined): string | null {
  const valor = preco && !preco.naoCotado ? valorDigitado(preco.valor) : null;
  return valor && item.quantidade ? emCentavos(centavos(valor, item.quantidade)) : null;
}

export type Resumo = {
  cotados: number;
  naoCotados: ItemPedido[];
  /** Id do item → mensagem. */
  erros: Record<string, string>;
  /** null quando algum item cotado não tem quantidade: soma parcial enganaria. */
  total: string | null;
};

/** Em branco = não fornece, como sempre foi; "não cotado" só diz isso em voz alta. */
export function resumir(itens: ItemPedido[], precos: Precos): Resumo {
  const r: Resumo = { cotados: 0, naoCotados: [], erros: {}, total: null };
  let soma = 0n;
  let completa = true;
  for (const item of itens) {
    const p = precos[item.id];
    if (!p || p.naoCotado || !p.valor.trim()) {
      r.naoCotados.push(item);
      continue;
    }
    const valor = valorDigitado(p.valor);
    if (!valor || /^[0.]+$/.test(valor)) {
      r.erros[item.id] = valor ? "O preço precisa ser maior que zero." : `Não entendi "${p.valor}". ${FORMATO_DO_PRECO}`;
      continue;
    }
    r.cotados += 1;
    if (item.quantidade) soma += centavos(valor, item.quantidade);
    else completa = false;
  }
  if (r.cotados > 0 && completa) r.total = emCentavos(soma);
  return r;
}

/** Itens em que a planilha diz um preço e a pessoa já tinha digitado outro. */
export function conflitos(lidos: { item_id: string; valor_unitario: string }[], precos: Precos): string[] {
  const igual = (a: string, b: string) => {
    const [x, cx] = inteiro(a);
    const [y, cy] = inteiro(b);
    return x * 10n ** BigInt(cy) === y * 10n ** BigInt(cx);
  };
  return lidos
    .filter(({ item_id, valor_unitario }) => {
      const p = precos[item_id];
      if (!p) return false;
      if (p.naoCotado) return true;
      if (!p.valor.trim()) return false;
      const digitado = valorDigitado(p.valor);
      return !digitado || !igual(digitado, valor_unitario);
    })
    .map((x) => x.item_id);
}

/** Só os cotados, com a unidade do pedido (ou dizendo que ele não a tem), como `lib/proposta-recebida.ts` lê. */
export function itensParaEnviar(itens: ItemPedido[], precos: Precos): string {
  return JSON.stringify(
    itens
      .filter((i) => precos[i.id] && !precos[i.id].naoCotado && precos[i.id].valor.trim())
      .map(({ id, unidade }) => ({ id, unidade: unidade || "não informada", ...precos[id] })),
  );
}

/** CNPJ com pontos e barra; o que não tem 14 dígitos fica como veio. */
export function cnpjFormatado(cnpj: string): string {
  const d = cnpj.replace(/\D/g, "");
  return d.length === 14 ? d.replace(/^(\d{2})(\d{3})(\d{3})(\d{4})(\d{2})$/, "$1.$2.$3/$4-$5") : cnpj;
}

/** "1000.0000" → "1000"; "2.5000" → "2,5". */
export const quantidadeLida = (q: string) => (q.includes(".") ? q.replace(/\.?0+$/, "") : q).replace(".", ",");

export function defeitoDoPdf(arquivo: { name: string; size: number } | null): string | null {
  if (!arquivo || arquivo.size === 0) return "Anexe a proposta assinada em PDF.";
  if (!/\.pdf$/i.test(arquivo.name)) return "O arquivo precisa ser um PDF.";
  return arquivo.size > LIMITE_DO_PDF ? "O PDF passa de 5 MB." : null;
}
