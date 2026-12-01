"use strict";

const stepView = document.querySelector("#step");
const feedback = document.querySelector("#feedback");
const back = document.querySelector("#back");
const cancel = document.querySelector("#cancel");
const token = location.hash.slice(1);
if (location.hash) history.replaceState(null, "", location.pathname);

const steps = {
  profile: {
    title: "Добавьте профиль",
    description: "Укажите имя, по которому будете выбирать этот аккаунт в Codex.",
    fields: [{name: "name", label: "Имя профиля", max: 96, placeholder: "Например, work", hint: "До 32 символов. Используйте латинские буквы, цифры, дефис и подчёркивание."}],
  },
  app: {
    title: "Данные приложения",
    description: "Создайте приложение на ",
    fields: [
      {name: "api_id", label: "API ID", inputMode: "numeric", max: 32, hint: "Число из настроек приложения Telegram."},
      {name: "api_hash", label: "API hash", type: "password", max: 64, hint: "32 символа из того же приложения."},
    ],
  },
  method: {
    title: "Выберите способ входа",
    description: "Подтвердите подключение с телефона, на котором уже открыт Telegram.",
  },
  phone: {
    title: "Введите номер телефона",
    description: "Telegram отправит код для входа.",
    fields: [{
      name: "phone", label: "Телефон с кодом страны", type: "tel", max: 96,
      placeholder: "+7 (900) 123-45-67", autocomplete: "tel",
      hint: "Можно вставить номер с пробелами, скобками и дефисами. Укажите код страны.",
    }],
    submit: "Получить код",
  },
  code: {
    title: "Введите код входа",
    description: "Введите код из сообщения в Telegram или по SMS.",
    fields: [{
      name: "code", label: "Код входа", type: "password", inputMode: "numeric",
      max: 64, autocomplete: "one-time-code", hint: "Можно вставить код целиком. Пробелы и дефисы будут убраны.",
    }],
    retry: "Проверьте код из последнего сообщения Telegram и попробуйте ещё раз.",
    submit: "Войти",
  },
  password: {
    title: "Двухэтапная проверка",
    description: "Введите пароль двухэтапной проверки вашего аккаунта Telegram.",
    fields: [{name: "password", label: "Пароль Telegram", type: "password", max: 4096}],
    retry: "Telegram не принял пароль. Проверьте раскладку и попробуйте ещё раз.",
    submit: "Подтвердить",
  },
  switch: {
    title: "Выберите активный профиль",
    description: "Codex будет работать с сообщениями выбранного аккаунта.",
  },
  qr: {
    title: "Отсканируйте QR-код",
    description: "В Telegram на телефоне откройте Настройки → Устройства → Подключить устройство.",
  },
  progress: {
    title: "Подождите немного",
    description: "Выполняем текущий шаг.",
  },
  retry: {
    title: "Повторите действие",
    description: "Устраните причину ошибки и попробуйте ещё раз в этой вкладке.",
  },
  cancelled: {
    title: "Настройка отменена",
    description: "Эту вкладку можно закрыть.",
  },
  offline: {
    title: "Мастер недоступен",
    description: "Откройте мастер Local Telegram Connector из Codex или терминала.",
  },
  reconnecting: {
    title: "Связь с мастером прервалась",
    description: "Пробуем подключиться снова. Если мастер закрыт, откройте его из Codex.",
  },
};

const errors = {
  already_authenticated: "Профиль уже подключён. Для нового аккаунта откройте добавление профиля.",
  invalid_profile_name: "Используйте до 32 латинских букв, цифр, дефисов и подчёркиваний. Начните с буквы или цифры.",
  profile_already_exists: "Профиль с таким именем уже существует. Введите другое имя.",
  profile_limit_reached: "Достигнут лимит профилей в этой установке.",
  profile_busy: "Дождитесь завершения текущей операции Telegram и попробуйте ещё раз.",
  no_profiles: "Сначала подключите аккаунт Telegram.",
  invalid_login_input: "Проверьте API ID и API hash приложения Telegram.",
  invalid_telegram_application: "Telegram отклонил данные приложения. Проверьте API ID и API hash.",
  invalid_phone_number: "Проверьте номер и код страны, например +7 (900) 123-45-67.",
  phone_number_banned: "Этот номер заблокирован в Telegram. Проверьте номер или используйте другой аккаунт.",
  credential_backend_unavailable: "Разблокируйте системное хранилище этого устройства и нажмите «Повторить».",
  credential_store_failed: "Не удалось обратиться к системному хранилищу. Разрешите доступ в системном диалоге или разблокируйте хранилище, затем нажмите «Повторить».",
  authentication_failed: "Подключение к Telegram не завершилось. Выберите способ входа и попробуйте ещё раз.",
  authentication_rate_limited: "Telegram ограничил число попыток. Попробуйте позже.",
  telegram_unreachable: "Telegram не ответил. Проверьте интернет и попробуйте ещё раз.",
  login_code_expired: "Срок действия кода истёк. Подтвердите номер, чтобы получить новый код.",
  qr_login_timeout: "Время сканирования истекло. Выберите вход по QR-коду, чтобы получить новый.",
  setup_timed_out: "Время настройки истекло. Откройте мастер снова.",
  user_account_required: "Для входа нужен аккаунт пользователя Telegram.",
};

let revision = -1;
let hasResult = false;
let sending = false;
let failures = 0;
const drafts = {name: "", api_id: "", phone: ""};

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function announce(message = "") {
  feedback.textContent = message;
  feedback.hidden = !message;
}

async function api(route, data = {}) {
  const response = await fetch(`/api/${route}`, {
    method: "POST",
    mode: "same-origin",
    credentials: "omit",
    cache: "no-store",
    // A same-origin referrer policy keeps Origin non-null for this POST.
    referrerPolicy: "same-origin",
    headers: {"Content-Type": "application/json", "X-Setup-Token": token},
    body: JSON.stringify(data),
    signal: AbortSignal.timeout(3500),
  });
  if (!response.ok) throw response.status;
  return response.json();
}

async function submit(values, current) {
  if (sending || current !== revision) return;
  sending = true;
  announce();
  const controls = [...stepView.querySelectorAll("button:not(:disabled), input")];
  controls.forEach(control => control.disabled = true);
  try {
    await api("submit", {revision: current, values});
    if (current === revision) stepView.querySelectorAll("input").forEach(input => input.value = "");
  } catch (status) {
    if (current === revision) {
      controls.forEach(control => control.disabled = false);
      announce(status === 400 ? "Проверьте введённые данные." : "Не удалось продолжить. Попробуйте ещё раз.");
    }
  } finally {
    sending = false;
  }
}

function formatPhone(value) {
  const input = value.trim().replace(/^tel:/i, "")
    .replace(/[０-９]/g, char => String(char.charCodeAt(0) - 0xff10))
    .replace(/[＋（）．／－]/g, char => String.fromCharCode(char.charCodeAt(0) - 0xfee0));
  const compact = input.replace(/[\s()./\u00ad\u061c\u200b\u200e\u200f\u202a-\u202e\u2066-\u2069‐‑‒–—−-]/gu, "");
  if (!/^(?:\+|00)?[1-9][0-9]{4,14}$/.test(compact)) return value;
  const international = "+" + compact.replace(/^(?:\+|00)/, "");
  return international
    .replace(/^\+7(\d{3})(\d{3})(\d{2})(\d{2})$/, "+7 ($1) $2-$3-$4")
    .replace(/^\+1(\d{3})(\d{3})(\d{4})$/, "+1 ($1) $2-$3");
}

function enablePhoneFormatting(input) {
  input.addEventListener("paste", event => {
    const pasted = event.clipboardData?.getData("text/plain");
    if (!pasted) return;
    const text = input.value.slice(0, input.selectionStart) + pasted + input.value.slice(input.selectionEnd);
    const formatted = formatPhone(text);
    if (formatted === text) return;
    event.preventDefault();
    input.value = formatted;
    drafts.phone = formatted;
  });
  input.addEventListener("blur", () => {
    input.value = formatPhone(input.value);
    drafts.phone = input.value;
  });
}

function passwordVisibility(input) {
  const toggle = element("button", "Показать пароль", "text-button password-toggle");
  toggle.type = "button";
  toggle.setAttribute("aria-controls", input.id);
  toggle.addEventListener("click", () => {
    const reveal = input.type === "password";
    input.type = reveal ? "text" : "password";
    toggle.textContent = reveal ? "Скрыть пароль" : "Показать пароль";
  });
  return toggle;
}

function makeForm(info, current) {
  const form = element("form");
  form.autocomplete = "off";
  for (const data of info.fields) {
    const field = element("div", "", "field");
    const label = element("label", data.label);
    const input = element("input");
    input.id = `input-${data.name}`;
    input.name = data.name;
    input.type = data.type || "text";
    input.maxLength = data.max;
    input.required = true;
    input.autocomplete = data.autocomplete || "off";
    input.spellcheck = false;
    input.autocapitalize = "off";
    if (data.inputMode) input.inputMode = data.inputMode;
    if (data.placeholder) input.placeholder = data.placeholder;
    if (Object.hasOwn(drafts, data.name)) {
      input.value = drafts[data.name];
      input.addEventListener("input", () => { drafts[data.name] = input.value; });
    }
    if (data.name === "phone") enablePhoneFormatting(input);
    label.htmlFor = input.id;
    field.append(label, input);
    if (data.name === "password") field.append(passwordVisibility(input));
    if (data.hint) {
      const hint = element("p", data.hint, "hint");
      hint.id = `hint-${data.name}`;
      input.setAttribute("aria-describedby", hint.id);
      field.append(hint);
    }
    form.append(field);
  }
  const button = element("button", info.submit || "Продолжить", "primary");
  button.type = "submit";
  form.append(button);
  form.addEventListener("submit", event => {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(form));
    if (values.phone) {
      values.phone = formatPhone(values.phone);
      drafts.phone = values.phone;
    }
    submit(values, current);
  });
  return form;
}

function makeChoices(choices, name, current) {
  const list = element("div", "", "choices");
  for (const {value, label, active} of choices) {
    const option = element("button", "", "choice");
    option.type = "button";
    option.append(element("span", label));
    if (active) {
      option.disabled = true;
      option.setAttribute("aria-current", "true");
      option.append(element("span", "Активный", "active"));
    } else {
      option.addEventListener("click", () => submit({[name]: value}, current));
    }
    list.append(option);
  }
  return list;
}

function render(state) {
  const previous = stepView.dataset.step;
  const {step} = state;
  stepView.dataset.step = step;
  revision = state.revision;
  announce();
  const terminal = ["complete", "error", "cancelled", "offline", "reconnecting"].includes(step);
  cancel.hidden = terminal;
  back.hidden = terminal || !state.can_back;
  back.disabled = false;
  stepView.setAttribute("aria-busy", String(step === "progress"));

  let info = steps[step];
  if (step === "complete") {
    info = {title: state.active ? "Профиль активен" : "Профиль добавлен", description: "Вернитесь в Codex. Эту вкладку можно закрыть."};
  } else if (step === "error") {
    info = {title: "Не удалось завершить настройку", description: errors[state.code] || "Откройте мастер снова, чтобы повторить попытку."};
  }
  const heading = element("h1", info.title);
  heading.tabIndex = -1;
  const description = element("p", info.description, "description");
  stepView.replaceChildren(element("p", step === "switch" ? "Переключение" : "Настройка", "section-label"), heading, description);

  if (step === "app") {
    const link = element("a", "my.telegram.org");
    link.href = "https://my.telegram.org/apps";
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    description.append(link, " и укажите два ключа. Они понадобятся только при первом подключении.");
  }
  if (info.fields) stepView.append(makeForm(info, revision));
  if (state.error) announce(errors[state.error] || "Не удалось выполнить действие. Попробуйте ещё раз.");
  else if (state.retry && info.retry) announce(info.retry);
  if ((state.error || state.retry) && info.fields?.length === 1) {
    const input = stepView.querySelector("input");
    input.setAttribute("aria-invalid", "true");
    input.setAttribute("aria-describedby", [input.getAttribute("aria-describedby"), "feedback"].filter(Boolean).join(" "));
    input.addEventListener("input", () => input.removeAttribute("aria-invalid"), {once: true});
  }

  if (step === "retry") {
    const retry = element("button", "Повторить", "primary retry");
    retry.type = "button";
    retry.addEventListener("click", () => submit({action: "retry"}, state.revision));
    stepView.append(retry);
  }

  if (step === "method") {
    stepView.append(makeChoices([
      {value: "qr", label: "Войти по QR-коду"},
      {value: "code", label: "Войти по номеру телефона"},
    ], "method", revision));
  }
  if (step === "switch") {
    const choices = state.profiles.map(name => ({value: name, label: name, active: name === state.active}));
    stepView.append(makeChoices(choices, "name", revision));
  }
  if (step === "qr") {
    const qr = element("div", "", "qr");
    const image = element("img");
    image.alt = "QR-код для входа в Telegram";
    image.src = state.image;
    qr.append(image);
    stepView.append(qr, element("p", "Отсканируйте код с этого экрана. Он обновляется автоматически.", "hint"));
  }
  if (step === "complete") {
    const name = element("p", state.profile, "profile-name");
    stepView.insertBefore(name, description);
  }
  if (previous !== step || state.retry || state.error) heading.focus({preventScroll: true});
}

async function poll() {
  try {
    const state = await api("state");
    failures = 0;
    if (state.revision > revision || stepView.dataset.step === "reconnecting") render(state);
    if (["complete", "error", "cancelled"].includes(state.step)) {
      hasResult = true;
      if (state.step !== "cancelled") await api("done", {revision});
    }
  } catch (status) {
    if (!hasResult && (status === 403 || status === 410)) {
      hasResult = true;
      render({step: "offline", revision: -1});
    } else if (!hasResult && ++failures === 3) {
      render({step: "reconnecting", revision});
    }
  }
  if (!hasResult) setTimeout(poll, failures ? 1500 : 450);
}

back.addEventListener("click", async () => {
  const current = revision;
  back.disabled = true;
  announce();
  try {
    await api("back", {revision: current});
    if (revision === current) stepView.querySelectorAll("input").forEach(input => input.value = "");
  } catch (status) {
    if (revision !== current || hasResult) return;
    back.disabled = false;
    if (status !== 409) announce("Не удалось вернуться. Попробуйте ещё раз.");
  }
});

cancel.addEventListener("click", async () => {
  cancel.disabled = true;
  try {
    await api("cancel");
    hasResult = true;
    render({step: "cancelled", revision});
  } catch (status) {
    if (status !== 409 && !hasResult) announce("Не удалось отменить. Закройте вкладку или попробуйте ещё раз.");
    cancel.disabled = false;
  }
});

if (/^[A-Za-z0-9_-]{43}$/.test(token)) poll();
else render({step: "offline", revision: -1});
