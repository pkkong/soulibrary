(function () {
    // Picks a deep accent colour from a cover image and exposes it as --blog-tint
    // on the closest [data-tint-target], so heroes take on the book's palette.
    const images = Array.from(document.querySelectorAll("img[data-tint-src]"));
    if (!images.length) return;

    function toHsl(r, g, b) {
        r /= 255; g /= 255; b /= 255;
        const max = Math.max(r, g, b);
        const min = Math.min(r, g, b);
        const l = (max + min) / 2;
        if (max === min) return [0, 0, l];
        const d = max - min;
        const s = l > 0.5 ? d / (2 - max - min) : d / (max + min);
        let h;
        if (max === r) h = (g - b) / d + (g < b ? 6 : 0);
        else if (max === g) h = (b - r) / d + 2;
        else h = (r - g) / d + 4;
        return [h * 60, s, l];
    }

    function pickTint(img) {
        const size = 48;
        const canvas = document.createElement("canvas");
        canvas.width = size;
        canvas.height = size;
        const ctx = canvas.getContext("2d", { willReadFrequently: true });
        if (!ctx) return null;
        ctx.drawImage(img, 0, 0, size, size);
        let data;
        try {
            data = ctx.getImageData(0, 0, size, size).data;
        } catch (error) {
            return null;
        }
        const buckets = new Map();
        for (let i = 0; i < data.length; i += 4) {
            const [h, s, l] = toHsl(data[i], data[i + 1], data[i + 2]);
            if (s < 0.22 || l < 0.12 || l > 0.82) continue;
            const key = Math.round(h / 20);
            const entry = buckets.get(key) || { weight: 0, h: 0, s: 0 };
            const weight = s * (1 - Math.abs(l - 0.45));
            entry.weight += weight;
            entry.h += h * weight;
            entry.s += s * weight;
            buckets.set(key, entry);
        }
        let best = null;
        buckets.forEach(entry => {
            if (!best || entry.weight > best.weight) best = entry;
        });
        if (!best || best.weight < 2) return null;
        const hue = Math.round(best.h / best.weight);
        const sat = Math.min(48, Math.round((best.s / best.weight) * 60));
        return { deep: `hsl(${hue} ${sat}% 17%)`, soft: `hsl(${hue} ${Math.min(sat, 30)}% 95%)` };
    }

    function apply(img) {
        const target = img.closest("[data-tint-target]");
        if (!target) return;
        const tint = pickTint(img);
        if (!tint) return;
        target.style.setProperty("--blog-tint", tint.deep);
        target.style.setProperty("--blog-tint-soft", tint.soft);
        target.dataset.tinted = "1";
    }

    images.forEach(img => {
        if (img.complete && img.naturalWidth) apply(img);
        else img.addEventListener("load", () => apply(img), { once: true });
    });
})();
