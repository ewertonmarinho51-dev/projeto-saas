"use server";

import { revalidatePath } from "next/cache";

import { chamarApi, ErroDaApi } from "@/lib/api";

export type EstadoDoEmitido = { erro: string | null; ok: string | null };

const UUID = /^[0-9a-f-]{36}$/i;
const POR_STATUS: Record<number, string> = {
  401: "Sua sessão expirou. Entre novamente.",
  403: "Só quem criou a pesquisa (ou o administrador) pode fazer isto.",
  404: "Relatório não encontrado.",
  409: "Este relatório já foi revogado.",
  422: "Informe um motivo de 5 a 500 caracteres.",
};

async function agir(pesquisa: string, id: string, ato: string, corpo: unknown, ok: string): Promise<EstadoDoEmitido> {
  if (!UUID.test(pesquisa) || !UUID.test(id)) return { erro: "Relatório inválido.", ok: null };
  try {
    await chamarApi(`/precos/relatorios-emitidos/${id}/${ato}`, { metodo: "POST", corpo });
  } catch (e) {
    return { erro: (e instanceof ErroDaApi && POR_STATUS[e.status]) || "Não foi possível concluir agora.", ok: null };
  }
  revalidatePath(`/app/precos/${pesquisa}`);
  return { erro: null, ok };
}

export async function revogarRelatorio(pesquisa: string, id: string, _: EstadoDoEmitido, form: FormData) {
  const motivo = String(form.get("motivo") ?? "").trim();
  if (motivo.length < 5 || motivo.length > 500) return { erro: POR_STATUS[422], ok: null };
  return agir(pesquisa, id, "revogacao", { motivo }, "Relatório revogado. Quem consultar o código verá a revogação.");
}

export async function definirAcesso(pesquisa: string, id: string, publico: boolean): Promise<EstadoDoEmitido> {
  return agir(
    pesquisa,
    id,
    "acesso",
    { publico: publico === true },
    publico ? "Download liberado para quem tem o código." : "Download público encerrado.",
  );
}
