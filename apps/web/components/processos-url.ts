import { hojeEmBrasilia } from "./data";

/**
 * Busca, filtros, ordem e página da lista de processos, todos na URL:
 * voltar, recarregar e compartilhar mantêm o que a pessoa via. O que não
 * passa aqui é ignorado, e a API valida de novo.
 */
export const SITUACOES = [
  { value: "andamento", label: "Em andamento" },
  { value: "em_elaboracao", label: "Em elaboração" },
  { value: "em_revisao", label: "Aguardando revisão" },
  { value: "aguardando_precos", label: "Aguardando pesquisa de preços" },
  { value: "concluido", label: "Concluídos" },
];
export const ETAPAS = [
  { value: "dfd", label: "DFD" },
  { value: "etp", label: "ETP" },
  { value: "mapa_riscos", label: "Mapa de Riscos" },
  { value: "tr", label: "TR" },
  { value: "edital", label: "Edital" },
  { value: "arp", label: "Ata de Registro de Preços" },
  { value: "concluido", label: "Concluído" },
];
export const PERIODOS = [
  { value: "7", label: "Últimos 7 dias" },
  { value: "30", label: "Últimos 30 dias" },
  { value: "90", label: "Últimos 90 dias" },
];

export type FiltrosDeProcessos = {
  q?: string;
  situacao?: string;
  etapa?: string;
  unidade?: string;
  periodo?: string;
  meus?: "1";
  ordenar?: "nome" | "atualizado";
  direcao?: "asc" | "desc";
  cursor?: string;
  /** Cursores das páginas já vistas, do primeiro ao último, separados por ponto. */
  anteriores?: string;
};
export type Busca = Record<string, string | string[] | undefined>;

const UUID = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
const CURSOR = /^[A-Za-z0-9_=-]{1,512}$/;
const CAMPOS = ["q", "situacao", "etapa", "unidade", "periodo", "meus", "ordenar", "direcao", "cursor", "anteriores"] as const;
/** O que é filtro de verdade: vira etiqueta e conta para "Limpar filtros". */
const FILTROS = ["q", "situacao", "etapa", "unidade", "periodo", "meus"] as const;
const PAGINAS_LEMBRADAS = 20;

export function lerFiltros(busca: Busca): FiltrosDeProcessos {
  const um = (k: string) => {
    const v = busca[k];
    return (Array.isArray(v) ? v[0] : v)?.trim() || undefined;
  };
  const da = (k: string, opcoes: { value: string }[]) => (opcoes.some((o) => o.value === um(k)) ? um(k) : undefined);
  const unidade = um("unidade");
  const ordenar = um("ordenar");
  const direcao = um("direcao");
  const cursor = um("cursor");
  const anteriores = um("anteriores");
  const f: FiltrosDeProcessos = {
    q: um("q")?.slice(0, 100),
    situacao: da("situacao", SITUACOES),
    etapa: da("etapa", ETAPAS),
    unidade: unidade && UUID.test(unidade) ? unidade : undefined,
    periodo: da("periodo", PERIODOS),
    meus: um("meus") === "1" ? "1" : undefined,
    ordenar: ordenar === "nome" || ordenar === "atualizado" ? ordenar : undefined,
    direcao: direcao === "asc" || direcao === "desc" ? direcao : undefined,
    cursor: cursor && CURSOR.test(cursor) ? cursor : undefined,
    anteriores: anteriores?.split(".").every((c) => CURSOR.test(c)) ? anteriores : undefined,
  };
  return f;
}

/** Endereço com a mudança pedida. Mudar filtro ou ordem volta à primeira página. */
export function endereco(f: FiltrosDeProcessos, muda: Partial<FiltrosDeProcessos> = {}): string {
  const novo: FiltrosDeProcessos = { ...f, cursor: undefined, anteriores: undefined, ...muda };
  const p = new URLSearchParams();
  for (const k of CAMPOS) if (novo[k]) p.set(k, novo[k]);
  const texto = p.toString();
  return texto ? `/app/processos?${texto}` : "/app/processos";
}

export const temFiltro = (f: FiltrosDeProcessos) => FILTROS.some((k) => f[k]);

/** Só a ordem fica: "Limpar filtros" não muda como a pessoa lê a lista. */
export const semFiltros = (f: FiltrosDeProcessos) => endereco({ ordenar: f.ordenar, direcao: f.direcao });

/**
 * O cursor só anda para a frente; a página anterior é lembrada na URL.
 * "" marca a primeira página, que não tem cursor.
 */
export function proximaPagina(f: FiltrosDeProcessos, proximo: string): string {
  const pilha = [...(f.anteriores?.split(".") ?? []), ...(f.cursor ? [f.cursor] : [])].slice(-PAGINAS_LEMBRADAS);
  return endereco(f, { cursor: proximo, anteriores: pilha.join(".") || undefined });
}

export function paginaAnterior(f: FiltrosDeProcessos): string {
  const pilha = f.anteriores?.split(".") ?? [];
  const cursor = pilha.pop();
  return endereco(f, { cursor, anteriores: pilha.join(".") || undefined });
}

/** O que vai para a API. Período vira data, contada no dia de Brasília. */
export function consultaDaApi(f: FiltrosDeProcessos, agora: Date = new Date()): string {
  const p = new URLSearchParams({ limit: "20" });
  for (const k of ["q", "situacao", "etapa", "unidade", "ordenar", "direcao", "cursor"] as const) if (f[k]) p.set(k, f[k]);
  if (f.meus) p.set("meus", "true");
  if (f.periodo) p.set("atualizado_desde", hojeEmBrasilia(new Date(agora.getTime() - Number(f.periodo) * 86_400_000)));
  return p.toString();
}

/** As etiquetas dos filtros ligados, cada uma com o endereço sem ela. */
export function filtrosAtivos(f: FiltrosDeProcessos, unidades: { id: string; nome: string }[]) {
  const rotulo = (opcoes: { value: string; label: string }[], v: string) => opcoes.find((o) => o.value === v)?.label ?? v;
  return [
    f.q && { chave: "Busca", valor: f.q, sem: endereco(f, { q: undefined }) },
    f.situacao && { chave: "Situação", valor: rotulo(SITUACOES, f.situacao), sem: endereco(f, { situacao: undefined }) },
    f.etapa && { chave: "Etapa", valor: rotulo(ETAPAS, f.etapa), sem: endereco(f, { etapa: undefined }) },
    f.unidade && {
      chave: "Unidade",
      valor: unidades.find((u) => u.id === f.unidade)?.nome ?? "Outra unidade",
      sem: endereco(f, { unidade: undefined }),
    },
    f.periodo && { chave: "Atualizado", valor: rotulo(PERIODOS, f.periodo), sem: endereco(f, { periodo: undefined }) },
    f.meus && { chave: "Abertos por", valor: "Mim", sem: endereco(f, { meus: undefined }) },
  ].filter((x) => !!x);
}
