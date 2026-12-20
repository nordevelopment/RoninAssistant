export const MAX_IMAGE_BYTES = 15 * 1024 * 1024;
export const MAX_IMAGE_WIDTH = 1024;
export const MAX_CHAT_IMAGES = 4;

const ALLOWED_MIME_TYPES = new Set([
  "image/jpeg",
  "image/jpg",
  "image/png",
  "image/webp",
  "image/gif",
  "image/bmp",
]);

const MAX_PNG_DATA_URL_LENGTH = 4 * 1024 * 1024;

export function formatFileSize(bytes) {
  if (bytes < 1024) {
    return `${bytes} B`;
  }
  if (bytes < 1024 * 1024) {
    return `${(bytes / 1024).toFixed(1)} KB`;
  }
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function validateImageFile(file) {
  if (!(file instanceof File)) {
    return { ok: false, error: "Invalid image file." };
  }
  const mime = String(file.type || "").toLowerCase();
  if (!mime || !ALLOWED_MIME_TYPES.has(mime)) {
    return {
      ok: false,
      error: `Unsupported format "${file.name || mime || "file"}". Use JPG, PNG, WebP, GIF, or BMP.`,
    };
  }
  if (file.size <= 0) {
    return { ok: false, error: `File "${file.name || "image"}" is empty.` };
  }
  if (file.size > MAX_IMAGE_BYTES) {
    return {
      ok: false,
      error: `File "${file.name || "image"}" is too large (${formatFileSize(file.size)}). Maximum size is 15 MB.`,
    };
  }
  return { ok: true };
}

function loadHtmlImage(file) {
  return new Promise((resolve, reject) => {
    const objectUrl = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      URL.revokeObjectURL(objectUrl);
      resolve({
        source: img,
        width: img.naturalWidth || img.width,
        height: img.naturalHeight || img.height,
        cleanup() {},
      });
    };
    img.onerror = () => {
      URL.revokeObjectURL(objectUrl);
      reject(new Error(`Failed to decode image "${file.name || "file"}".`));
    };
    img.src = objectUrl;
  });
}

async function decodeImageSource(file) {
  if (typeof createImageBitmap === "function") {
    try {
      const bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
      return {
        source: bitmap,
        width: bitmap.width,
        height: bitmap.height,
        cleanup() {
          bitmap.close();
        },
      };
    } catch {
      // Fall back to HTMLImageElement if createImageBitmap options are unsupported.
    }
  }
  return loadHtmlImage(file);
}

export async function resizeImageForSend(file, { maxWidth = MAX_IMAGE_WIDTH, quality = 0.9 } = {}) {
  const check = validateImageFile(file);
  if (!check.ok) {
    throw new Error(check.error);
  }

  const decoded = await decodeImageSource(file);
  try {
    const srcWidth = decoded.width;
    const srcHeight = decoded.height;
    if (!srcWidth || !srcHeight) {
      throw new Error(`Invalid image dimensions for "${file.name || "file"}".`);
    }

    const scale = srcWidth > maxWidth ? maxWidth / srcWidth : 1;
    const targetWidth = Math.max(1, Math.round(srcWidth * scale));
    const targetHeight = Math.max(1, Math.round(srcHeight * scale));

    const canvas = document.createElement("canvas");
    canvas.width = targetWidth;
    canvas.height = targetHeight;

    const ctx = canvas.getContext("2d");
    if (!ctx) {
      throw new Error("Failed to initialize Canvas for image processing.");
    }
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = "high";
    ctx.drawImage(decoded.source, 0, 0, targetWidth, targetHeight);

    const mime = String(file.type || "").toLowerCase();
    let dataUrl;
    if (mime === "image/png") {
      dataUrl = canvas.toDataURL("image/png");
      if (dataUrl.length > MAX_PNG_DATA_URL_LENGTH) {
        dataUrl = canvas.toDataURL("image/jpeg", quality);
      }
    } else {
      dataUrl = canvas.toDataURL("image/jpeg", quality);
    }

    return {
      dataUrl,
      width: targetWidth,
      height: targetHeight,
    };
  } finally {
    decoded.cleanup();
  }
}
