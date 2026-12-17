import Link from "next/link";

export default function IssuerNotFound() {
  return (
    <div className="mx-auto flex max-w-xl flex-col items-start gap-3 rounded-xl border border-line bg-surface shadow-panel p-6">
      <h1 className="text-lg font-semibold">Эмитент не найден</h1>
      <p className="text-sm text-muted">
        В базе нет эмитента с таким ИНН. Проверьте номер или вернитесь к скринеру.
      </p>
      <Link
        href="/"
        className="rounded-md border border-line px-3 py-1.5 text-sm transition-colors hover:border-accent hover:text-accent"
      >
        К скринеру ЦФА
      </Link>
    </div>
  );
}
