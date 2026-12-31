import type { BadgeVariant } from "@/design-system";
import type { AssinaturaConferida } from "@/lib/api";

/** Filtros da lista de fornecedores na URL; a API valida e filtra. */
export const SITUACAO: Record<string, { rotulo: string; contador: string; cor: BadgeVariant }> = {
  pendente: { rotulo: "Pendente de análise", contador: "Pendentes de análise", cor: "warning" },
  aceita: { rotulo: "Aceita", contador: "Aceitas", cor: "success" },
  recusada: { rotulo: "Recusada", contador: "Recusadas", cor: "neutral" },
  aguardando: { rotulo: "Aguardando resposta", contador: "Aguardando resposta", cor: "info" },
  vencida: { rotulo: "Prazo vencido", contador: "Prazo vencido", cor: "neutral" },
  cancelada: { rotulo: "Cancelada", contador: "Canceladas", cor: "neutral" },
};
/** O que a pessoa viu. Nenhuma opção diz "verificada": o sistema não valida certificado. */
export const ASSINATURA: Record<AssinaturaConferida, string> = {
  manuscrita: "Assinatura manuscrita vista no PDF",
  digital_nao_validada: "Assinatura digital presente, sem validação do certificado",
  nao_localizada: "Assinatura não localizada",
};
export const ORIGENS = [
  { value: "convite", label: "Convite pelo portal" },
  { value: "manual", label: "Registro manual" },
];
export const ORDENS = [
  { value: "criada:desc", label: "Mais novas primeiro" },
  { value: "prazo:asc", label: "Prazo mais próximo" },
  { value: "recebida:desc", label: "Recebidas por último" },
  { value: "empresa:asc", label: "Empresa, de A a Z" },
  { value: "itens:desc", label: "Mais itens respondidos" },
];

export type FiltrosDeCotacoes = { situacao?: string; origem?: string; q?: string; ordem?: string; pagina?: string };
const CAMPOS = ["situacao", "origem", "q", "ordem", "pagina"] as const;

export function lerFiltrosDeCotacoes(busca: Record<string, string | string[] | undefined>): FiltrosDeCotacoes {
  const um = (k: string) => {
    const v = busca[k];
    return (Array.isArray(v) ? v[0] : v)?.trim() || undefined;
  };
  const situacao = um("situacao");
  const pagina = um("pagina");
  return {
    situacao: situacao && Object.hasOwn(SITUACAO, situacao) ? situacao : undefined,
    origem: ORIGENS.find((o) => o.value === um("origem"))?.value,
    q: um("q")?.slice(0, 100),
    ordem: ORDENS.find((o) => o.value === um("ordem"))?.value,
    pagina: pagina && /^[1-9]\d?$/.test(pagina) ? pagina : undefined,
  };
}

/** Mudar qualquer filtro volta à primeira página. */
export function enderecoDasCotacoes(pesquisa: string, f: FiltrosDeCotacoes, muda: Partial<FiltrosDeCotacoes> = {}): string {
  const novo: FiltrosDeCotacoes = { ...f, pagina: undefined, ...muda };
  const p = new URLSearchParams();
  for (const k of CAMPOS) if (novo[k]) p.set(k, novo[k]);
  const texto = p.toString();
  return `/app/precos/${pesquisa}/fornecedores${texto ? `?${texto}` : ""}`;
}

export function consultaDasCotacoes(f: FiltrosDeCotacoes): string {
  const [ordenar, direcao] = (f.ordem ?? ORDENS[0].value).split(":");
  const p = new URLSearchParams({ ordenar, direcao });
  for (const k of ["situacao", "origem", "q", "pagina"] as const) if (f[k]) p.set(k, f[k]);
  return p.toString();
}
