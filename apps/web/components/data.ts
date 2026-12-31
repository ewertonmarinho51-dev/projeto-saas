/**
 * Datas de tela sempre no horário de Brasília. Sem o fuso explícito, o
 * servidor (UTC) e o navegador escrevem dias diferentes à noite: a página
 * chega com uma data e o React a troca (erro de hidratação).
 */
const FUSO = "America/Sao_Paulo";
const DIA = new Intl.DateTimeFormat("pt-BR", { dateStyle: "short", timeZone: FUSO });
const INSTANTE = new Intl.DateTimeFormat("pt-BR", { dateStyle: "short", timeStyle: "short", timeZone: FUSO });
const ISO = new Intl.DateTimeFormat("en-CA", { year: "numeric", month: "2-digit", day: "2-digit", timeZone: FUSO });

/** 27/12/2026, ou "—" sem data legível. */
export function diaDeBrasilia(instante: string | null | undefined): string {
  const d = new Date(instante ?? "");
  return Number.isNaN(d.getTime()) ? "—" : DIA.format(d);
}

/** O dia de hoje em Brasília, como `<input type="date">` espera (2026-12-27). */
export function hojeEmBrasilia(agora: Date = new Date()): string {
  return ISO.format(agora);
}

/** 27/12/2026, 14:05 (horário de Brasília), ou "—" sem instante legível. */
export function instanteDeBrasilia(instante: string | null | undefined): string {
  const d = new Date(instante ?? "");
  return Number.isNaN(d.getTime()) ? "—" : INSTANTE.format(d);
}
