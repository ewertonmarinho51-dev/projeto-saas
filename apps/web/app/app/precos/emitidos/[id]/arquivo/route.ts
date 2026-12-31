import { baixarDaApi, ErroDaApi } from "@/lib/api";
import { recusarDownload, repassarArquivo } from "@/lib/download";

const UUID = /^[0-9a-f-]{36}$/i;

/** Original arquivado de uma emissão. Quem autoriza é o banco, com a sessão de quem pede. */
export async function GET(_: Request, { params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  if (!UUID.test(id)) return recusarDownload("NOT_FOUND", 404);
  try {
    return await repassarArquivo(await baixarDaApi(`/precos/relatorios-emitidos/${id}/arquivo`));
  } catch (e) {
    return recusarDownload(e instanceof ErroDaApi ? e.codigo : "UNAVAILABLE", e instanceof ErroDaApi ? e.status : 503);
  }
}
