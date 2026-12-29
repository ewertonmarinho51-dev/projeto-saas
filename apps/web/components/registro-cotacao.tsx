"use client";

import { useRouter } from "next/navigation";
import { useState, useTransition, type FormEvent } from "react";

import { registrarCotacao, type EstadoDoRegistro } from "@/app/app/precos/externa";
import { Alert, Button, Card, Field, FileUpload, Input, Select, Textarea } from "@/design-system";

import { CamposDePreco } from "./campos-de-preco";
import { defeitoDoPdf, itensParaEnviar, resumir, type ItemPedido, type Precos } from "./proposta";
import { emReais } from "./valor-digitado";

const MEIOS = ["E-mail", "Ofício", "Protocolo", "Outro"];

/** Proposta que chegou fora do portal. O PDF é tão obrigatório quanto lá. */
export function RegistroDeCotacao({ pesquisa, itens, hoje }: { pesquisa: string; itens: ItemPedido[]; hoje: string }) {
  const router = useRouter();
  const [chave] = useState(() => crypto.randomUUID());
  const [precos, setPrecos] = useState<Precos>({});
  const [erros, setErros] = useState<Record<string, string>>({});
  const [pdf, setPdf] = useState<File | null>(null);
  const [estado, setEstado] = useState<EstadoDoRegistro>({ erro: null });
  const [enviando, iniciar] = useTransition();
  const resumo = resumir(itens, precos);
  const existente = estado.duplicada ? `/app/precos/${pesquisa}/fornecedores/${estado.convite}` : null;

  function enviar(evento: FormEvent<HTMLFormElement>) {
    evento.preventDefault();
    if (enviando) return;
    const form = new FormData(evento.currentTarget);
    setErros(resumo.erros);
    const comErro = Object.keys(resumo.erros)[0];
    const defeito = comErro
      ? "Há preço que não entendemos. Corrija os campos marcados."
      : resumo.cotados === 0
        ? "Informe o preço de pelo menos um item."
        : defeitoDoPdf(pdf);
    if (comErro) document.getElementById(`valor_${comErro}`)?.focus();
    if (defeito || !pdf) return setEstado({ erro: defeito });
    form.set("chave", chave);
    form.set("anexo", pdf);
    form.set("itens", itensParaEnviar(itens, precos));
    iniciar(async () => {
      try {
        const r = await registrarCotacao(pesquisa, form);
        setEstado(r);
        if (r.convite && !r.duplicada) router.push(`/app/precos/${pesquisa}/fornecedores/${r.convite}`);
      } catch {
        setEstado({ erro: "A conexão caiu. Tudo continua aqui: envie de novo, sem risco de duplicar." });
      }
    });
  }

  return (
    <form onSubmit={enviar} className="grid gap-6">
      <Card title="Empresa" divided>
        <div className="grid gap-5 sm:grid-cols-2">
          <Field label="CNPJ do fornecedor" htmlFor="cnpj" required>
            <Input id="cnpj" name="cnpj" required minLength={14} maxLength={20} autoComplete="off" />
          </Field>
          <Field label="Razão social" htmlFor="fornecedor" required>
            <Input id="fornecedor" name="fornecedor" required minLength={2} maxLength={200} autoComplete="off" />
          </Field>
          <Field label="Quem respondeu" htmlFor="respondente" required>
            <Input id="respondente" name="respondente" required minLength={3} maxLength={200} autoComplete="off" />
          </Field>
          <Field label="Cargo" htmlFor="cargo" optional>
            <Input id="cargo" name="cargo" maxLength={120} autoComplete="off" />
          </Field>
          <Field label="E-mail" htmlFor="email" optional>
            <Input id="email" name="email" type="email" maxLength={200} autoComplete="off" />
          </Field>
          <Field label="Telefone" htmlFor="telefone" optional>
            <Input id="telefone" name="telefone" type="tel" maxLength={40} autoComplete="off" />
          </Field>
        </div>
      </Card>
      <Card title="Como chegou" divided>
        <div className="grid gap-5 sm:grid-cols-2">
          <Field label="Meio" htmlFor="meio" required>
            <Select id="meio" name="meio" required options={MEIOS} />
          </Field>
          <Field label="Referência" htmlFor="referencia" required help="Número do ofício, do protocolo ou assunto do e-mail.">
            <Input id="referencia" name="referencia" required minLength={3} maxLength={250} aria-describedby="referencia-ajuda" />
          </Field>
          <Field label="Data da proposta" htmlFor="data" required>
            <Input id="data" name="data" type="date" required max={hoje} />
          </Field>
          <Field label="Proposta válida até" htmlFor="valida_ate" required>
            <Input id="valida_ate" name="valida_ate" type="date" required />
          </Field>
          <Field label="Por que este fornecedor" htmlFor="justificativa" required className="sm:col-span-2">
            <Textarea id="justificativa" name="justificativa" rows={2} required minLength={15} maxLength={2000} />
          </Field>
          <Field label="Condições de entrega e pagamento" htmlFor="condicoes" optional className="sm:col-span-2">
            <Textarea id="condicoes" name="condicoes" rows={2} maxLength={1000} />
          </Field>
        </div>
      </Card>
      <Card title="Preços da proposta" subtitle="Como estão no PDF. Deixe em branco, ou marque como não cotado, o que a empresa não ofereceu." divided>
        <CamposDePreco
          itens={itens}
          precos={precos}
          erros={erros}
          mudar={(id, p) => {
            setPrecos((x) => ({ ...x, [id]: p }));
            setErros(({ [id]: _, ...resto }) => resto);
          }}
        />
      </Card>
      <p role="status">
        {resumo.cotados} de {itens.length} itens com preço.
        {resumo.total && (
          <>
            {" "}
            Total: <strong className="gc-num">R$ {emReais(resumo.total)}</strong>
          </>
        )}
      </p>
      <Card title="Proposta assinada" divided>
        <FileUpload
          title="Arraste a proposta assinada ou"
          action="escolha o arquivo"
          hint="Obrigatório. PDF sem senha, até 5 MB"
          accept=".pdf,application/pdf"
          multiple={false}
          inputLabel="Proposta assinada em PDF"
          files={pdf ? [{ name: pdf.name, meta: `${Math.max(1, Math.round(pdf.size / 1024))} KB`, icon: "file-pdf" }] : []}
          onFiles={([arquivo]) => {
            if (!arquivo) return;
            setPdf(arquivo);
            setEstado({ erro: defeitoDoPdf(arquivo) });
          }}
          onRemove={() => setPdf(null)}
        />
      </Card>
      <div aria-live="assertive">
        {existente && (
          <Alert
            variant="warning"
            title="Esta cotação já está registrada"
            actions={
              <Button size="sm" variant="secondary" href={existente}>
                Abrir cotação existente
              </Button>
            }
          >
            A mesma empresa já cotou um destes itens, ou o PDF é o mesmo. Nada foi gravado agora.
          </Alert>
        )}
        {estado.erro && <Alert variant="error" title={estado.erro} />}
      </div>
      <div>
        <Button type="submit" size="lg" loading={enviando}>
          {enviando ? "Registrando" : "Registrar cotação"}
        </Button>
      </div>
    </form>
  );
}
