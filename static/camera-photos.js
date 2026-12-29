// Keeps every shot taken with a camera input (the browser only holds the last one).
const MAX_SIDE = 2000;

async function shrink(file) {
  try {
    const image = await createImageBitmap(file);
    const scale = Math.min(1, MAX_SIDE / Math.max(image.width, image.height));
    if (scale === 1 && file.size <= 2 * 1024 * 1024) return file;
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(image.width * scale);
    canvas.height = Math.round(image.height * scale);
    canvas.getContext("2d").drawImage(image, 0, 0, canvas.width, canvas.height);
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.85));
    return blob ? new File([blob], "camara.jpg", { type: "image/jpeg" }) : file;
  } catch {
    return file;
  }
}

document.querySelectorAll("input[data-camera]").forEach((input) => {
  const shots = new DataTransfer();
  const status = input.nextElementSibling;
  input.addEventListener("change", async () => {
    const taken = Array.from(input.files);
    const submit = input.form.querySelector('[type="submit"]');
    submit.disabled = true;
    for (const file of taken) shots.items.add(await shrink(file));
    input.files = shots.files;
    submit.disabled = false;
    const count = shots.files.length;
    if (count) status.textContent = `${count} foto${count === 1 ? "" : "s"} lista${count === 1 ? "" : "s"} para subir.`;
  });
});
