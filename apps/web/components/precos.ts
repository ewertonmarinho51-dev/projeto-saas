import type { DesfechoDoLote, ItemDePesquisa } from "@/lib/api";
import type { ProcessStatus } from "@/design-system";
import { situacaoDoItem } from "@/components/situacao";

/**
 * Períodos da busca de preços, como o servidor escolhe num portal de
 * cotação. O teto é 1 ano: a IN 65/2021 (art. 5º, II) admite contratações
 * similares do último ano — a API recusa acima de 365
 * (`execucao.JANELA_MAXIMA_DIAS`). "Último ano" é o padrão.
 */
export const JANELA_PADRAO_DIAS = 365;
export const JANELAS_DA_BUSCA: { value: string; label: string }[] = [
  { value: "30", label: "Últimos 30 dias" },
  { value: "60", label: "Últimos 60 dias" },
  { value: "90", label: "Últimos 90 dias" },
  { value: "120", label: "Últimos 120 dias" },
  { value: "180", label: "Últimos 180 dias" },
  { value: String(JANELA_PADRAO_DIAS), label: "Último ano" },
];

/**
 * Rótulos dos códigos que a API devolve (os mesmos CHECKs da 0021).
 * Código desconhecido aparece como veio: esconder seria pior que mostrar.
 */
const ESTADO_PESQUISA: Record<string, string> = {
  draft: "Rascunho",
  queued: "Na fila",
  running: "Coletando",
  partial: "Coleta parcial",
  review: "Em revisão",
  completed: "Concluída",
  applied: "Aplicada ao processo",
  archived: "Arquivada",
  failed: "Falhou",
};

const ESTADO_ITEM: Record<string, string> = {
  pending: "Pendente",
  searching: "Buscando",
  matching: "Comparando",
  review: "Em revisão",
  complete: "Concluído",
  incomplete: "Incompleto",
  error: "Erro",
};

const METODO: Record<string, string> = {
  media: "Média",
  mediana: "Mediana",
  menor: "Menor preço",
  manual: "Manual",
};

const STATUS_REFERENCIA: Record<string, string> = {
  candidate: "Candidata",
  selected: "Na cesta",
  rejected: "Excluída",
  warning: "Atenção",
  manual_review: "Revisão manual",
};

const NATUREZA: Record<string, string> = {
  praticado: "Preço praticado",
  homologado: "Homologado",
  contratado: "Contratado",
  adjudicado: "Adjudicado",
  estimado_origem: "Estimado na origem",
  proposta: "Proposta",
  outro: "Outro",
};

const rotulo = (mapa: Record<string, string>) => (codigo: string | null | undefined) =>
  codigo ? (mapa[codigo] ?? codigo) : "";

export const rotuloEstadoPesquisa = rotulo(ESTADO_PESQUISA);
export const rotuloEstadoItem = rotulo(ESTADO_ITEM);
export const rotuloMetodo = rotulo(METODO);
export const rotuloStatusReferencia = rotulo(STATUS_REFERENCIA);
export const rotuloNatureza = rotulo(NATUREZA);

/** Data ISO (aaaa-mm-dd ou carimbo) para dd/mm/aaaa, sem passar por fuso. */
export function dataCurta(valor: string | null | undefined): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(valor ?? "");
  return m ? `${m[3]}/${m[2]}/${m[1]}` : "";
}

/** O que já está na cesta, pela regra do domínio: selecionada ou mantida com atenção. */
export const naCesta = (r: { status: string }) => r.status === "selected" || r.status === "warning";

/**
 * Cor do rótulo de equivalência (`src/precos/equivalencia.py`): só o que
 * entra sozinho na cesta é verde; similar pede o servidor; incompatível é erro.
 */
export function varianteDaEquivalencia(rotulo: string | undefined): "success" | "warning" | "error" | "neutral" {
  if (rotulo === "mesmo item" || rotulo === "equivalente comprovado") return "success";
  if (rotulo === "similar para revisão") return "warning";
  if (rotulo === "incompatível") return "error";
  return "neutral";
}

/**
 * Falhas do lote que se resolvem pedindo de novo, sem mudar nada: a sessão
 * que venceu no meio (o token do usuário dura 1 h) e o banco que não
 * respondeu. A tela retoma sozinha — o recorte novo não refaz o que já foi
 * feito, e a chave da retomada é a do lote que parou (uma retomada por lote).
 */
export const RETOMAVEIS = new Set(["SESSION_EXPIRED", "DATABASE_UNAVAILABLE"]);

/** Rótulos do desfecho do lote (`cotacoes.DESFECHOS`), na ordem do resumo. */
export const DESFECHOS_DO_LOTE: [DesfechoDoLote, string][] = [
  ["pronto_para_revisao", "Pronto para revisão"],
  ["revisar_similaridade", "Revisar similaridade"],
  ["revisar_cv", "Revisar CV"],
  ["revisar_atipico", "Revisar preço atípico"],
  ["definir_embalagem", "Definir embalagem"],
  ["amostra_insuficiente", "Amostra insuficiente"],
  ["sem_referencia_compativel", "Sem referência compatível"],
  ["consulta_parcial", "Consulta parcial"],
  ["falha_tecnica", "Falha técnica"],
  ["ja_resolvido", "Já resolvido"],
];

/**
 * Ordem da lista: primeiro o que exige atenção do servidor (falha, sem
 * referência, amostra curta, CV, similaridade), depois as propostas aptas,
 * por último o concluído. Dentro de cada grupo, a ordem da planilha.
 */
const PESO_DA_PENDENCIA: Record<string, number> = {
  falha_tecnica: 0,
  consulta_parcial: 1,
  sem_referencia_compativel: 2,
  amostra_insuficiente: 3,
  revisar_cv: 4,
  revisar_atipico: 4,
  definir_embalagem: 4,
  revisar_similaridade: 5,
};

export function prioridadeDoItem(
  item: Pick<ItemDePesquisa, "estado" | "preco_estimado" | "revisao_cv" | "pendencia" | "apta" | "numero">,
): [number, number, number] {
  if (item.estado === "complete") return [3, 0, item.numero];
  if (item.apta) return [2, 0, item.numero];
  if (itemPendente(item)) return [0, PESO_DA_PENDENCIA[item.pendencia ?? ""] ?? 6, item.numero];
  return [1, 0, item.numero];
}

export function ordenarPorAtencao<T extends Parameters<typeof prioridadeDoItem>[0]>(itens: T[]): T[] {
  return [...itens].sort((a, b) => {
    const [x, y] = [prioridadeDoItem(a), prioridadeDoItem(b)];
    return x[0] - y[0] || x[1] - y[1] || x[2] - y[2];
  });
}

/**
 * O item que atende a todos os critérios automáticos (3 a 5 referências, CV
 * até 25%, sem pendência — `proposta_apta` no domínio) foi CONCLUÍDO PELO
 * SISTEMA, mas não aprovado: a decisão final é do servidor. A tela diz as
 * duas coisas no mesmo selo, em verde. Aprovado pelo servidor é `complete`.
 */
export const ROTULO_CONCLUIDO_PELO_SISTEMA = "Concluído pelo sistema • Pendente de avaliação";

const concluidoPeloSistema = (item: Pick<ItemDePesquisa, "estado" | "apta">) =>
  item.estado === "review" && item.apta;

export function rotuloSituacaoDoItem(item: Pick<ItemDePesquisa, "estado" | "apta">): string {
  return concluidoPeloSistema(item) ? ROTULO_CONCLUIDO_PELO_SISTEMA : rotuloEstadoItem(item.estado);
}

/** Cor e ícone do selo: verde para o concluído pelo sistema, como o aprovado. */
export function situacaoDoItemNaTela(item: Pick<ItemDePesquisa, "estado" | "apta">): ProcessStatus {
  return concluidoPeloSistema(item) ? "concluido" : situacaoDoItem(item.estado);
}

/** Rótulo curto da pendência do item na lista ("" quando não há). */
export function rotuloDaPendencia(item: Pick<ItemDePesquisa, "estado" | "pendencia" | "apta">): string {
  if (item.estado === "complete") return "";
  // o selo já diz "Pendente de avaliação"
  if (item.apta) return "";
  return DESFECHOS_DO_LOTE.find(([chave]) => chave === item.pendencia)?.[1] ?? "";
}

/**
 * Pendente = ainda sem preço proposto defensável: o mesmo critério do
 * "Reprocessar pendentes" no servidor (`execucao.precisa_de_reprocesso`).
 * Concluído nunca é pendente.
 */
export function itemPendente(item: Pick<ItemDePesquisa, "estado" | "preco_estimado" | "revisao_cv">): boolean {
  if (item.estado === "complete") return false;
  if (["pending", "searching", "matching", "error", "incomplete"].includes(item.estado)) return true;
  return !item.preco_estimado || !!item.revisao_cv;
}

/** O comparativo depois do rótulo ("conferido: …; diverge: …"), ou "". */
export function comparativoDaEquivalencia(detalhe: string | undefined): string {
  const partes = (detalhe ?? "").split(" — ");
  return partes.length > 1 ? partes.slice(1).join(" · ") : "";
}

/**
 * O próximo item a concluir depois de `atual`, na ordem da pesquisa (o número
 * do item): primeiro os que vêm depois, depois os de antes. `null` quando não
 * sobra nenhum — a tela volta ao resumo.
 */
export function proximoAConcluir(
  itens: { id: string; numero: number; estado: string }[],
  atual: string,
): string | null {
  const ordem = [...itens].sort((a, b) => a.numero - b.numero);
  const i = ordem.findIndex((x) => x.id === atual);
  const giro = i < 0 ? ordem : [...ordem.slice(i + 1), ...ordem.slice(0, i)];
  return giro.find((x) => x.id !== atual && x.estado !== "complete")?.id ?? null;
}
