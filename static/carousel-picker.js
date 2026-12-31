(() => {
  const picker = document.querySelector("[data-carousel-picker]");
  if (!picker) return;

  const max = Number(picker.dataset.max);
  const order = picker.querySelector("[data-carousel-order]");
  const count = picker.querySelector("[data-carousel-count]");
  const status = picker.querySelector("[data-carousel-status]");
  const buttons = new Map(
    Array.from(picker.querySelectorAll("[data-photo-id]"), (button) => [button.dataset.photoId, button]),
  );
  let selected = Array.from(order.querySelectorAll('input[name="photo_ids"]'), (input) => input.value);

  const control = (text, label, disabled, action) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn btn-sm btn-outline-primary";
    button.textContent = text;
    button.setAttribute("aria-label", label);
    button.disabled = disabled;
    button.addEventListener("click", action);
    return button;
  };

  const move = (index, step) => {
    [selected[index], selected[index + step]] = [selected[index + step], selected[index]];
    changed();
  };

  const toggle = (id) => {
    if (selected.includes(id)) {
      selected = selected.filter((value) => value !== id);
    } else if (selected.length < max) {
      selected.push(id);
    } else {
      status.textContent = `Ya elegiste ${max} fotos. Quitá una para agregar otra.`;
      return;
    }
    changed();
  };

  const render = () => {
    order.replaceChildren(...selected.map((id, index) => {
      const item = document.createElement("li");
      const input = document.createElement("input");
      input.type = "hidden";
      input.name = "photo_ids";
      input.value = id;
      const image = buttons.get(id).querySelector("img").cloneNode();
      image.alt = buttons.get(id).querySelector(".carousel-photo-caption").textContent.trim();
      const controls = document.createElement("div");
      controls.append(
        control("◀", `Mover antes la foto ${index + 1}`, index === 0, () => move(index, -1)),
        control("✕", `Quitar la foto ${index + 1}`, false, () => toggle(id)),
        control("▶", `Mover después la foto ${index + 1}`, index === selected.length - 1, () => move(index, 1)),
      );
      const number = document.createElement("strong");
      number.textContent = index + 1;
      item.append(input, number, image, controls);
      return item;
    }));
    buttons.forEach((button, id) => {
      const position = selected.indexOf(id) + 1;
      const number = button.querySelector("[data-carousel-number]");
      button.setAttribute("aria-pressed", String(position > 0));
      number.hidden = position === 0;
      number.textContent = position || "";
    });
    count.textContent = selected.length;
  };

  const changed = () => {
    render();
    status.textContent = "Hay cambios sin guardar.";
  };

  buttons.forEach((button, id) => button.addEventListener("click", () => toggle(id)));
  render();
})();
