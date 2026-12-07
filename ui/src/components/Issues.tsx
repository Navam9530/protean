import { AlertTriangle } from "lucide-react";
import type { Issue } from "../types/issue";
import { sentence } from "../state/issues";

/** The messages of the issues about one field, coloured by how bad they are. */
export default function Issues({ list }: { list: Issue[] }) {
  return <>{list.map((i, k) => <p key={k} className={`issue ${i.severity}`}><AlertTriangle size={12} /> {sentence(i.message)}</p>)}</>;
}
