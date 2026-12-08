import { toast } from "@/components/ui/toast";

export async function copyText(label: string, text: string, announce = true): Promise<boolean> {
  try {
    if (!navigator.clipboard?.writeText) throw new Error("Clipboard unavailable");
    await navigator.clipboard.writeText(text);
    if (announce) toast.info(`已复制${label}`, text);
    return true;
  } catch {
    toast.warn(`无法复制${label}`);
    return false;
  }
}
