export type BlocoDeTexto = { tipo: "p"; texto: string } | { tipo: "ul"; itens: { texto: string; nivel: number }[] };

const ITEM = /^(\s*)[-•*]\s+(.+)$/;

/**
 * O GovBot responde em texto puro. Linha em branco separa parágrafos e linha
 * iniciada por traço é item de lista; sem isto, os itens saíam colados num
 * parágrafo só. Nada de HTML: quem desenha é o React, com texto escapado.
 */
export function blocosDeTexto(texto: string): BlocoDeTexto[] {
  const blocos: BlocoDeTexto[] = [];
  let aberto = false; // a linha anterior continua o bloco atual?
  for (const linha of texto.split(/\r?\n/)) {
    const item = ITEM.exec(linha);
    const ultimo = blocos.at(-1);
    if (item) {
      const novo = { texto: item[2].trim(), nivel: item[1].length >= 2 ? 1 : 0 };
      if (ultimo?.tipo === "ul") ultimo.itens.push(novo);
      else blocos.push({ tipo: "ul", itens: [novo] });
      aberto = true;
    } else if (!linha.trim()) {
      aberto = false;
    } else if (aberto && ultimo?.tipo === "ul") {
      ultimo.itens[ultimo.itens.length - 1].texto += ` ${linha.trim()}`;
    } else if (aberto && ultimo?.tipo === "p") {
      ultimo.texto += ` ${linha.trim()}`;
    } else {
      blocos.push({ tipo: "p", texto: linha.trim() });
      aberto = true;
    }
  }
  return blocos;
}
