import { isReadToolResult, type ExtensionAPI } from "@earendil-works/pi-coding-agent";

export default function (pi: ExtensionAPI) {
  pi.on("tool_result", (event) => {
    if (!isReadToolResult(event) || event.isError || event.content.length !== 1) return;

    const block = event.content[0];
    if (block.type !== "text" || !block.text) return;

    const offset = event.input.offset;
    const firstLine = typeof offset === "number" && Number.isFinite(offset)
      ? Math.max(1, Math.trunc(offset))
      : 1;
    const truncation = event.details?.truncation;
    if (truncation?.firstLineExceedsLimit) return;

    let source = block.text;
    if (truncation?.truncated) {
      if (!source.startsWith(truncation.content)) return;
      source = truncation.content;
    } else {
      // A caller-supplied limit can add a continuation notice without truncation metadata.
      const limit = event.input.limit;
      const notice = /\n\n\[\d+ more lines in file\. Use offset=(\d+) to continue\.\]$/.exec(source);
      if (notice && typeof limit === "number" && Number(notice[1]) === firstLine + limit) {
        const preceding = source.slice(0, notice.index);
        if (preceding.split("\n").length === limit) source = preceding;
      }
    }

    const paginated = source.length < block.text.length;
    if (!source && !paginated) return;
    const lines = source.split("\n");
    const trailingNewline = !paginated && source.endsWith("\n");
    if (trailingNewline) lines.pop();

    const numbered = lines.map((line, index) => `${firstLine + index}: ${line}`).join("\n");
    const text = numbered + (trailingNewline ? "\n" : "") + block.text.slice(source.length);

    return { content: [{ ...block, text }], structuredContent: text };
  });
}
