import { Button, Field, Input } from "@/design-system";

/** Campo do código, em GET: funciona sem JavaScript e pelo teclado. */
export function ConsultaDeCodigo({ valor = "", erro }: { valor?: string; erro?: string }) {
  return (
    <form action="/verificar" method="get" className="grid max-w-[calc(var(--space-16)*8)] gap-4">
      <Field
        label="Código de verificação"
        htmlFor="codigo"
        error={erro}
        help="São 16 letras e números, no rodapé de cada página. Ex.: 7K3M-9QXA-2B4D-HV8E."
      >
        <Input
          id="codigo"
          name="codigo"
          size="lg"
          defaultValue={valor}
          maxLength={40}
          required
          autoComplete="off"
          autoCapitalize="characters"
          spellCheck={false}
          invalid={Boolean(erro)}
          aria-describedby={erro ? "codigo-erro" : "codigo-ajuda"}
        />
      </Field>
      <Button type="submit" size="lg" icon="magnifying-glass" className="justify-self-start">
        Verificar
      </Button>
    </form>
  );
}
