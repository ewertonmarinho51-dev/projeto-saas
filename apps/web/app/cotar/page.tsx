import type { Metadata } from "next";

import { RespostaDoFornecedor } from "@/components/resposta-fornecedor";
import { Logo } from "@/design-system";

export const metadata: Metadata = {
  title: "Responder cotação",
  robots: { index: false, follow: false },
  referrer: "no-referrer",
};

/** Página do fornecedor convidado. Sem conta e sem menu: só o pedido e a resposta. */
export default function Cotar() {
  return (
    <main id="conteudo" className="gc-base mx-auto grid max-w-5xl gap-6 px-4 py-8">
      <Logo />
      <RespostaDoFornecedor />
    </main>
  );
}
