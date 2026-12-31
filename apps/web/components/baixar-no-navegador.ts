/** Entrega um arquivo que já está na memória, sem ida ao servidor. */
export function baixarNoNavegador(nome: string, tipo: string, conteudo: BlobPart): void {
  const endereco = URL.createObjectURL(new Blob([conteudo], { type: tipo }));
  const link = document.createElement("a");
  link.href = endereco;
  link.download = nome;
  link.click();
  // O navegador lê o blob depois do clique; revogar na hora cancela em alguns.
  setTimeout(() => URL.revokeObjectURL(endereco), 10_000);
}
