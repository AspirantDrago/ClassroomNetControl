export async function copyText(text: string, container: HTMLElement) {
    if (navigator.clipboard?.writeText) {
        try {await navigator.clipboard.writeText(text); return;} catch { /* Support HTTP sites with the selection fallback. */ }
    }
    const focused = document.activeElement;
    const selection = document.createElement("textarea");
    selection.value = text;
    selection.readOnly = true;
    selection.style.cssText = "position:fixed;top:0;left:0;width:1px;height:1px;opacity:0";
    // A modal dialog makes elements outside its top layer inert.
    container.appendChild(selection);
    try {
        selection.focus({preventScroll: true});
        selection.select();
        if (!document.execCommand("copy")) throw new Error("Не удалось скопировать. Выделите текст вручную.");
    } finally {
        selection.remove();
        if (focused instanceof HTMLElement) focused.focus({preventScroll: true});
    }
}
