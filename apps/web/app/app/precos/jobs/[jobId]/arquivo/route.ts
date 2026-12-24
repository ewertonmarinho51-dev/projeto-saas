import { baixarDaApi, ErroDaApi } from "@/lib/api";
import { recusarDownload, repassarArquivo } from "@/lib/download";

const UUID = /^[0-9a-f-]{36}$/i;

/**
 * Download do relatório gerado.
 *
 * O navegador não fala com a API: a sessão vem do cookie, o token vai pelo
 * servidor, e a API entrega o arquivo só ao dono do job (RLS da 0031). O
 * corpo passa direto, sem ser lido aqui. Tipo fora da lista vira erro, não
 * download: nada que o navegador possa interpretar como página sai daqui.
 */
export async function GET(_: Request, { params }: { params: Promise<{ jobId: string }> }) {
  const { jobId } = await params;
  if (!UUID.test(jobId)) return recusarDownload("NOT_FOUND", 404);
  try {
    return await repassarArquivo(await baixarDaApi(`/jobs/${jobId}/artefato`));
  } catch (e) {
    return recusarDownload(e instanceof ErroDaApi ? e.codigo : "UNAVAILABLE", e instanceof ErroDaApi ? e.status : 503);
  }
}
