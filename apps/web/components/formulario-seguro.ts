"use client";

import { unstable_rethrow } from "next/navigation";
import { startTransition, useActionState, useEffect, useRef, useState, useTransition, type FormEvent } from "react";

/**
 * Formulário e ato que não perdem o que a pessoa digitou (jornada do
 * servidor, QA-01 e QA-02).
 *
 * Dois defeitos com a mesma raiz, o `<form action={...}>` do React 19:
 *
 * * ao terminar a action, o React LIMPA o formulário — também quando o
 *   servidor recusou. Um campo errado apagava todos os outros;
 * * se a chamada nem chega (rede caiu, sessão encerrada), a promessa rejeita
 *   dentro da transição e a tela inteira vira a página de erro.
 */
export const SEM_RESPOSTA =
  "O servidor não respondeu: a conexão pode ter caído ou sua sessão pode ter terminado. O que você preencheu continua aqui.";

type ComErro = { erro: string | null };

/** Chama a action; redirecionamento segue seu caminho, falha de rede vira mensagem. */
export async function comResposta<E extends ComErro>(anterior: E, chamar: () => Promise<E>): Promise<E> {
  try {
    return await chamar();
  } catch (e) {
    unstable_rethrow(e); // `redirect()` e `notFound()` do Next também chegam como exceção
    return { ...anterior, ok: null, erro: SEM_RESPOSTA };
  }
}

/**
 * `useActionState` para formulário com dado digitado. Espalhe `props` no
 * `<form>`: o envio passa por `onSubmit`, então quem decide limpar é a tela.
 * `limparQuando` diz em que resultado o formulário volta ao começo (incluir
 * outro item); sem ele, nada é limpo.
 */
export function useFormularioSeguro<E extends ComErro>(
  acao: (estado: Awaited<E>, form: FormData) => Promise<E>,
  inicial: Awaited<E>,
  limparQuando?: (estado: E) => boolean,
) {
  const [estado, executar, enviando] = useActionState<E, FormData>(
    (anterior, form) => comResposta<E>(anterior as E, () => acao(anterior, form)),
    inicial,
  );
  const enviado = useRef<HTMLFormElement | null>(null);
  useEffect(() => {
    if (limparQuando?.(estado as E)) enviado.current?.reset();
    // Só um resultado NOVO limpa: `estado` muda de identidade a cada envio.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [estado]);
  const onSubmit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    if (enviando) return;
    const form = e.currentTarget;
    const dados = new FormData(form, (e.nativeEvent as SubmitEvent).submitter);
    enviado.current = form;
    startTransition(() => executar(dados));
  };
  return { estado: estado as E, enviando, props: { action: executar, onSubmit } };
}

/** Ato de um clique que redireciona no sucesso; no erro, a mensagem fica ao lado. */
export function useAtoSeguro<E extends ComErro>(inicial: E) {
  const [estado, setEstado] = useState<E>(inicial);
  const [ocupado, executar] = useTransition();
  return {
    estado,
    ocupado,
    rodar: (chamar: () => Promise<E>) => executar(async () => setEstado(await comResposta(inicial, chamar))),
  };
}

const PERGUNTA = "Há alterações que ainda não foram salvas. Sair desta página e descartá-las?";

/**
 * Avisa antes de perder o que não foi salvo (QA-03): fechar ou recarregar a
 * aba, e clicar num link do sistema. O botão Voltar do navegador dentro do
 * app não passa por aqui: o Next não oferece como segurá-lo.
 */
export function useAvisoDeSaida(sujo: boolean) {
  useEffect(() => {
    if (!sujo) return;
    const aoFechar = (e: BeforeUnloadEvent) => e.preventDefault();
    const aoClicar = (e: MouseEvent) => {
      if (e.defaultPrevented || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
      const link = (e.target as Element | null)?.closest?.("a[href]") as HTMLAnchorElement | null;
      if (!link || link.hasAttribute("download") || (link.target && link.target !== "_self")) return;
      const destino = new URL(link.href, location.href);
      const mesmaPagina = destino.pathname === location.pathname && destino.search === location.search;
      // Outra origem recarrega o documento: quem pergunta é o `beforeunload`.
      if (destino.origin !== location.origin || mesmaPagina || window.confirm(PERGUNTA)) return;
      e.preventDefault();
      e.stopPropagation();
    };
    addEventListener("beforeunload", aoFechar);
    document.addEventListener("click", aoClicar, { capture: true });
    return () => {
      removeEventListener("beforeunload", aoFechar);
      document.removeEventListener("click", aoClicar, { capture: true });
    };
  }, [sujo]);
}
