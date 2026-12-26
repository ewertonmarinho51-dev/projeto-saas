/**
 * "1.234,56" → "1234.56". Texto a texto: preço não passa por `Number`.
 * Devolve null quando não dá para saber o que a pessoa quis dizer — "1.234"
 * pode ser mil e tantos ou um e pouco, e adivinhar aqui erra o preço.
 */
export function valorDigitado(texto: string): string | null {
  const t = texto.replace(/^\s*R\$/, "").trim();
  if (/^(\d+|\d{1,3}(\.\d{3})+),\d{1,4}$/.test(t)) return t.replaceAll(".", "").replace(",", ".");
  if (/^\d{1,9}$/.test(t)) return t;
  return /^\d{1,9}\.(\d{1,2}|\d{4})$/.test(t) ? t : null;
}

/** "1234.5000" → "1.234,50"; as casas além de duas só aparecem se dizem algo. */
export function emReais(valor: string): string {
  const [inteiro, casas = ""] = valor.split(".");
  return `${inteiro.replace(/\B(?=(\d{3})+$)/g, ".")},${casas.replace(/0+$/, "").padEnd(2, "0")}`;
}
