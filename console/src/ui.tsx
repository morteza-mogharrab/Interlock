export function Status({ value }: { value: string }) {
  return <span className={`pill ${value}`}>{value.replace("_", " ")}</span>;
}

export function Decision({ value }: { value: string }) {
  return <span className={`pill d-${value}`}>{value.replace("_", " ")}</span>;
}

export function when(iso: string | null | undefined): string {
  return iso ? new Date(iso).toLocaleString() : "";
}

export function ErrorLine({ error }: { error: string | null }) {
  return error ? <p className="error">{error}</p> : null;
}
