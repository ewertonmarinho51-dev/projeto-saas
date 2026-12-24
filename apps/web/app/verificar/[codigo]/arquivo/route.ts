import { codigoParaEndereco } from "@/components/verificacao";
import { recusarDownload, repassarArquivo } from "@/lib/download";
import { chamarVerificacao } from "@/lib/verificacao";

/** Arquivo original para quem tem o código, se o órgão liberou. Sem sessão. */
export async function GET(_: Request, { params }: { params: Promise<{ codigo: string }> }) {
  const codigo = codigoParaEndereco((await params).codigo);
  if (!codigo) return recusarDownload("NOT_FOUND", 404);
  try {
    return await repassarArquivo(await chamarVerificacao(codigo, "/arquivo"));
  } catch {
    return recusarDownload("UNAVAILABLE", 503);
  }
}
