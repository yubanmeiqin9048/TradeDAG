/**
 * 跨页跳转的来源标记：目标页通过 `from` 参数得知要返回的位置，返回后由来源页按深链恢复选中项。
 * 来源只接受站内已知路由，且不嵌套（来源自身带的 `from` 会被剥离），避免返回链越积越长。
 */
import { shortId } from "@/lib/format";
import { navigationSnapshot } from "@/lib/navigation";

const WORKSPACE_LABEL: Record<string, string> = {
  "": "总览",
  overview: "总览",
  pending: "盘中执行",
  execution: "委托与成交",
  fills: "委托与成交",
  workflows: "工作流",
  formulas: "公式库",
  units: "账户账本",
  plugins: "设置",
};

function stripFrom(hash: string): string {
  const q = hash.indexOf("?");
  if (q < 0) return hash;
  const params = new URLSearchParams(hash.slice(q + 1));
  params.delete("from");
  const rest = params.toString();
  return rest ? `${hash.slice(0, q)}?${rest}` : hash.slice(0, q);
}

/** 给目标链接追加来源；来源为空、未知或无效时原样返回，来源本身的 `from` 会被剥离。 */
export function withFrom(href: string, origin: string): string {
  const cleaned = stripFrom(origin);
  if (!parseFrom(cleaned)) return href;
  const sep = href.includes("?") ? "&" : "?";
  return `${href}${sep}from=${encodeURIComponent(cleaned)}`;
}

/** 以当前页面为来源生成跨页链接，渲染时读取当前 hash。 */
export function linkFrom(href: string): string {
  return withFrom(href, navigationSnapshot());
}

/** 只接受以 `#/` 开头、指向已知工作区路由且不含嵌套 `from` 的来源。 */
export function parseFrom(raw: string | null | undefined): string | undefined {
  if (!raw || !raw.startsWith("#/")) return undefined;
  const head = raw.slice(2).split(/[/?]/)[0] ?? "";
  if (!Object.prototype.hasOwnProperty.call(WORKSPACE_LABEL, head)) return undefined;
  if (/[?&]from=/.test(raw)) return undefined;
  return raw;
}

/** 返回条文案，例如「盘中执行 · P-1a2b3c」。 */
export function fromLabel(from: string): string {
  const path = from.slice(2).split("?")[0] ?? "";
  const [head, kind, id] = path.split("/");
  const workspace = WORKSPACE_LABEL[head ?? ""] ?? "";
  let detail = "";
  try {
    if (head === "pending" && kind === "plans" && id) detail = shortId(decodeURIComponent(id), "P-");
    else if (head === "execution" && kind === "orders" && id) detail = shortId(decodeURIComponent(id), "O-");
    else if (head === "units" && kind && kind !== "unassigned" && kind !== "fee-rule") {
      detail = shortId(decodeURIComponent(kind), "U-");
    } else if (head === "workflows" && kind) {
      detail = shortId(decodeURIComponent(kind), "W-");
    }
  } catch {
    detail = "";
  }
  return detail ? `${workspace} · ${detail}` : workspace;
}
