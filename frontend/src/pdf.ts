import type { Content, TDocumentDefinitions } from "pdfmake/interfaces";

/** The rendered report as HTML the PDF library understands. */
function printableHtml(report: HTMLElement): string {
  const copy = report.cloneNode(true) as HTMLElement;
  // the PDF library ignores form controls, so write task-list checkboxes as text
  copy.querySelectorAll<HTMLInputElement>('input[type="checkbox"]').forEach((box) => {
    box.replaceWith(box.checked ? "[x] " : "[ ] ");
  });
  // never fetch remote pictures just to make a PDF: keep their description
  copy.querySelectorAll("img").forEach((img) => img.replaceWith(img.alt));
  return copy.innerHTML;
}

/** "Yapay Zeka: Giriş" -> "Yapay Zeka Giriş 2026-12-22.pdf" (without characters Windows forbids). */
function fileName(title: string): string {
  const safe = title.replace(/[\\/:*?"<>|\p{Cc}]+/gu, " ").replace(/\s+/g, " ").trim().slice(0, 80).trim();
  const now = new Date();
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${safe || "Capri report"} ${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}.pdf`;
}

/** Save the rendered report as an A4 PDF with selectable text. */
export async function downloadPdf(report: HTMLElement): Promise<void> {
  // loaded on first use: the PDF engine and its fonts are bigger than the rest of the app
  const [{ default: pdfMake }, { default: fonts }, { default: htmlToPdfmake }] = await Promise.all([
    import("pdfmake/build/pdfmake"),
    import("pdfmake/build/vfs_fonts"),
    import("html-to-pdfmake"),
  ]);
  pdfMake.addVirtualFileSystem(fonts);

  const doc: TDocumentDefinitions = {
    pageSize: "A4",
    pageMargins: [50, 50, 50, 55],
    defaultStyle: { fontSize: 11, lineHeight: 1.25 },
    content: htmlToPdfmake(printableHtml(report), {
      removeExtraBlanks: true,
      tableAutoSize: true,
      defaultStyles: {
        h1: { fontSize: 20, bold: true, marginTop: 4, marginBottom: 8 },
        h2: { fontSize: 15, bold: true, marginTop: 10, marginBottom: 5 },
        h3: { fontSize: 12.5, bold: true, marginTop: 8, marginBottom: 4 },
        p: { margin: [0, 0, 0, 7] },
        th: { bold: true, fillColor: "#eeeeee" },
        a: { color: "#0645ad", decoration: "underline" },
      },
    }) as Content,
    footer: (page, pages) => ({ text: `${page} / ${pages}`, alignment: "center", fontSize: 9, color: "#777777", margin: [0, 20, 0, 0] }),
  };
  await pdfMake.createPdf(doc).download(fileName(report.querySelector("h1, h2, h3")?.textContent ?? ""));
}
