(() => {
  "use strict";
  const KEY = "__CHAT2API_WORKER_AUTO_LOGIN_V154__";
  if (globalThis[KEY]) return;
  const state = { active: null, kind: null, task: null, pendingLogoutAttempt: null, code: null, codeAt: 0, otpUnavailable: false, cancelled: false };
  globalThis[KEY] = state;
  const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
  const trustedPage = raw => {
    try {
      const url = new URL(raw);
      return url.protocol === "https:" && (
        ["chatgpt.com", "www.chatgpt.com", "chat.openai.com", "auth.openai.com", "login.openai.com"].includes(url.hostname)
      );
    } catch (_) { return false; }
  };

  async function report(attemptId, status, extra = {}) {
    await trySendSocket({
      type: "extension.status",
      metadata: {
        worker_login_attempt_id: attemptId,
        worker_login_recovery_state: status,
        ...extra,
      },
    });
  }

  // Runs in Chrome's isolated extension world. No credentials are saved to
  // local/session storage, logged, or passed to a website other than the
  // validated ChatGPT/OpenAI sign-in page.
  function loginStep(username, password, otp, previousAction, previousUrl) {
    if (location.protocol !== "https:" || !["chatgpt.com", "www.chatgpt.com", "chat.openai.com", "auth.openai.com", "login.openai.com"].includes(location.hostname)) return { phase: "blocked_origin" };
    const visible = node => {
      if (!node || !(node instanceof HTMLElement)) return false;
      const rect = node.getBoundingClientRect();
      const style = getComputedStyle(node);
      return rect.width > 0 && rect.height > 0 && style.visibility !== "hidden" && style.display !== "none";
    };
    const first = selectors => selectors.map(selector => [...document.querySelectorAll(selector)].find(visible)).find(Boolean);
    const alreadySubmitted = phase => previousAction === phase + ":" + location.href && previousUrl === location.href;
    const setValue = (input, value) => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
      if (!setter) return false;
      setter.call(input, value);
      input.dispatchEvent(new Event("input", { bubbles: true }));
      input.dispatchEvent(new Event("change", { bubbles: true }));
      return true;
    };
    const submit = input => {
      const form = input.closest("form");
      const button = form && [...form.querySelectorAll("button[type=submit],input[type=submit],button:not([type])")].find(visible);
      if (button) button.click();
      else if (form) form.requestSubmit();
    };
    const warnings = [...document.querySelectorAll("[role=alert],[aria-live=assertive]")]
      .filter(visible).map(node => String(node.textContent || "").slice(0, 150)).join(" ");
    if (/incorrect password|wrong password|invalid password|密码错误|账户或密码不正确/i.test(warnings)) return { phase: "credentials_rejected" };
    if (first(["iframe[src*='captcha']", "[data-sitekey]", ".cf-turnstile"])) {
      return { phase: "challenge" };
    }
    const codeInput = first([
      "input[autocomplete='one-time-code']", "input[name='code']", "input[name='otp']",
      "input[id*='otp']", "input[aria-label*='verification code' i]",
    ]);
    if (codeInput) {
      if (!otp) return { phase: "need_totp" };
      if (alreadySubmitted("totp_submitted")) return { phase: "awaiting_page" };
      setValue(codeInput, otp);
      submit(codeInput);
      return { phase: "totp_submitted" };
    }
    const passwordInput = first(["input[type='password'][autocomplete='current-password']", "input[type='password']"]);
    if (passwordInput) {
      if (alreadySubmitted("password_submitted")) return { phase: "awaiting_page" };
      const email = first(["input[type='email']", "input[autocomplete='username']", "input[name='username']"]);
      if (email) setValue(email, username);
      setValue(passwordInput, password);
      submit(passwordInput);
      return { phase: "password_submitted" };
    }
    const emailInput = first(["input[type='email']", "input[autocomplete='username']", "input[name='username']"]);
    if (emailInput) {
      if (alreadySubmitted("email_submitted")) return { phase: "awaiting_page" };
      setValue(emailInput, username);
      submit(emailInput);
      return { phase: "email_submitted" };
    }
    const loginControl = [...document.querySelectorAll("a,button")].find(node =>
      visible(node) && /^(log in|sign in|登录)$/i.test(String(node.innerText || node.textContent || "").trim())
    );
    if (loginControl && /^(chatgpt\.com|www\.chatgpt\.com|chat\.openai\.com)$/.test(location.hostname)) {
      if (alreadySubmitted("login_opened")) return { phase: "awaiting_page" };
      loginControl.click();
      return { phase: "login_opened" };
    }
    return { phase: "awaiting_page" };
  }

  async function automate(message) {
    const attemptId = String(message.attempt_id || "");
    const login = globalThis.__CHAT2API_LOGIN_READINESS_V27__;
    let lastAction = "";
    let lastActionAt = 0;
    let lastCodeRequest = 0;
    let lastUrl = "";
    let lastPhase = "";
    let lastProgressAt = Date.now();
    try {
      if (!/^[A-Za-z0-9_-]{12,64}$/.test(attemptId) || typeof login?.openAutomaticLoginWindow !== "function") throw Error("unavailable");
      await report(attemptId, "automating", { worker_login_progress: "正在定位此 Worker 专属登录标签页" });
      const surface = await login.openAutomaticLoginWindow();
      if (!Number.isInteger(surface?.tab_id)) throw Error("login_window_missing");
      await report(attemptId, "automating", { worker_login_progress: "已定位登录标签页，正在检查登录页面" });
      const deadline = Date.now() + 150000;
      while (Date.now() < deadline) {
        if (state.cancelled) return;
        const snapshot = await login.detect(true).catch(() => null);
        if (state.cancelled || state.active !== attemptId) return;
        if (snapshot?.state === "ready" && snapshot.composer_ready === true &&
            Number(snapshot.checked_at_ms) >= Number(message.started_at_ms || 0)) {
          await report(attemptId, "logged_in", { worker_login_progress: "Worker 已确认 ChatGPT 登录成功" });
          if (typeof sendExtensionStatus === "function") await sendExtensionStatus(false).catch(() => {});
          return;
        }
        const tab = await chrome.tabs.get(surface.tab_id).catch(() => null);
        if (state.cancelled || state.active !== attemptId) return;
        if (!tab) {
          await report(attemptId, "failed", { worker_login_progress: "登录标签页已关闭或无法访问，请重新触发登录" });
          return;
        }
        const url = tab.url || tab.pendingUrl || "";
        if (!trustedPage(url)) {
          if (Date.now() - lastProgressAt > 30000) {
            await report(attemptId, "failed", { worker_login_progress: "登录标签页未进入受信任的 ChatGPT/OpenAI 页面，自动登录已停止" });
            return;
          }
          await delay(1200);
          continue;
        }
        const now = Date.now();
        // Avoid re-submitting credentials to an unchanged form after an
        // authentication error. A URL change or new field stage is allowed.
        if (lastAction && lastUrl === url && now - lastActionAt < 4500) {
          await delay(1200);
          continue;
        }
        if (state.cancelled || state.active !== attemptId) return;
        const currentCode = state.code && Date.now() - state.codeAt < 22000 ? state.code : "";
        let injected;
        try {
          injected = await chrome.scripting.executeScript({
            target: { tabId: surface.tab_id },
            func: loginStep,
            args: [message.username, message.password, currentCode, lastAction, lastUrl],
          });
        } catch (error) {
          const kind = String(error?.name || "Error").replace(/[^A-Za-z0-9_-]/g, "").slice(0, 32) || "Error";
          await report(attemptId, "failed", {
            worker_login_progress: "无法在登录标签页执行自动化脚本（" + kind + "），请检查 Worker 扩展权限或更新扩展",
          });
          return;
        }
        if (state.cancelled) return;
        const phase = injected?.[0]?.result?.phase || "";
        if (!phase) {
          await report(attemptId, "failed", { worker_login_progress: "自动化脚本未返回页面状态，已停止登录；请检查扩展运行状态" });
          return;
        }
        const progressLabels = {
          login_opened: "正在打开 ChatGPT 登录页面",
          email_submitted: "邮箱已提交，等待密码页面",
          password_submitted: "密码已提交，等待身份验证",
          totp_submitted: "FA2 验证码已提交，正在验证会话",
        };
        if (phase !== lastPhase) {
          lastPhase = phase;
          lastProgressAt = Date.now();
        }
        if (progressLabels[phase]) {
          await report(attemptId, "automating", { worker_login_progress: progressLabels[phase] });
        }
        if (phase === "challenge") {
          await report(attemptId, "manual_required", { worker_login_progress: "检测到 CAPTCHA 或额外安全验证，请在 Worker 浏览器中人工完成验证" });
          return;
        }
        if (phase === "credentials_rejected") {
          await report(attemptId, "failed", { worker_login_progress: "ChatGPT 拒绝了当前账户凭据，请检查账户信息后重试" });
          return;
        }
        if (phase === "blocked_origin") {
          await report(attemptId, "failed", { worker_login_progress: "当前页面不属于受信任的 ChatGPT/OpenAI 登录域名，已阻止自动填写" });
          return;
        }
        if (phase === "need_totp") {
          if (state.otpUnavailable) {
            await report(attemptId, "manual_required", { worker_login_progress: "当前 Worker 未配置可用的 TOTP 验证器，请人工完成验证" });
            return;
          }
          if (now - lastCodeRequest > 5000) {
            lastCodeRequest = now;
            await report(attemptId, "waiting_otp", { worker_login_totp_request_attempt_id: attemptId });
          }
          await delay(1200);
          continue;
        }
        if (phase === "totp_submitted") {
          state.code = null;
          state.codeAt = 0;
        }
        if (phase !== "awaiting_page") {
          const action = phase + ":" + url;
          if (lastAction === action && now - lastActionAt < 20000) {
            await report(attemptId, "manual_required", { worker_login_progress: "登录页面重复停留在同一操作阶段，请人工检查当前页面" });
            return;
          }
          lastAction = action;
          lastActionAt = now;
          lastUrl = url;
        }
        if (phase === "awaiting_page" && Date.now() - lastProgressAt > 45000) {
          await report(attemptId, "failed", { worker_login_progress: "登录页面 45 秒内没有出现可识别的邮箱、密码或验证码控件，自动登录已停止" });
          return;
        }
        await delay(1200);
      }
      await report(attemptId, "failed", { worker_login_progress: "自动登录超过 150 秒仍未完成，已超时终止；可重新触发或使用人工接管" });
    } catch (error) {
      const kind = String(error?.name || "Error").replace(/[^A-Za-z0-9_-]/g, "").slice(0, 32) || "Error";
      await report(attemptId, "failed", { worker_login_progress: "自动登录执行异常（" + kind + "），请检查 Worker 扩展运行状态" });
    } finally {
      if (state.active === attemptId) {
        state.active = null;
        state.kind = null;
        state.code = null;
        state.codeAt = 0;
        state.otpUnavailable = false;
        state.cancelled = false;
      }
    }
  }

  function logoutStep() {
    if (location.protocol !== "https:" ||
        !["chatgpt.com", "www.chatgpt.com", "chat.openai.com"].includes(location.hostname)) {
      return { phase: "blocked_origin" };
    }
    const visible = node => {
      if (!node || !(node instanceof HTMLElement)) return false;
      const rect = node.getBoundingClientRect();
      const style = getComputedStyle(node);
      return rect.width > 0 && rect.height > 0 && style.visibility !== "hidden" && style.display !== "none";
    };
    const nodes = [...document.querySelectorAll("button,a,[role=menuitem]")].filter(visible);
    const logout = nodes.find(node => /^(log out|sign out|退出登录|退出)$/i.test(
      String(node.innerText || node.textContent || "").trim()
    ));
    if (logout) {
      logout.click();
      return { phase: "logout_clicked" };
    }
    const account = nodes.find(node => {
      const label = String(node.getAttribute("aria-label") || "") + " " +
        String(node.getAttribute("data-testid") || "") + " " +
        String(node.getAttribute("title") || "");
      return /profile|account|user menu|用户菜单|账户菜单|个人资料/i.test(label);
    });
    if (account) {
      account.click();
      return { phase: "menu_opened" };
    }
    return { phase: "logout_control_not_found" };
  }

  async function logout(message) {
    const attemptId = String(message.attempt_id || "");
    const login = globalThis.__CHAT2API_LOGIN_READINESS_V27__;
    try {
      if (!/^[A-Za-z0-9_-]{12,64}$/.test(attemptId) ||
          typeof login?.openAutomaticLoginWindow !== "function") throw Error("unavailable");
      if (state.active && state.active !== attemptId) throw Error("another_worker_login_task_active");
      state.active = attemptId;
      state.kind = "logout";
      state.cancelled = false;
      await report(attemptId, "logging_out");
      const surface = await login.openAutomaticLoginWindow();
      if (!Number.isInteger(surface?.tab_id)) throw Error("login_window_missing");
      const deadline = Date.now() + 45000;
      let lastPhase = "";
      let phaseAt = 0;
      while (Date.now() < deadline) {
        if (state.cancelled) return;
        const snapshot = await login.detect(true).catch(() => null);
        if (snapshot?.state === "login_required") {
          if (typeof sendExtensionStatus === "function") await sendExtensionStatus(false).catch(() => {});
          await report(attemptId, "logged_out", { worker_login_progress: "Worker 已确认 ChatGPT 会话退出" });
          return;
        }
        if (lastPhase === "logout_clicked") { await delay(1200); continue; }
        const tab = await chrome.tabs.get(surface.tab_id).catch(() => null);
        if (!tab) {
          await report(attemptId, "logout_failed", {
            worker_login_progress: "退出登录标签页已关闭或无法访问，请重新触发退出",
          });
          return;
        }
        const url = tab.url || tab.pendingUrl || "";
        if (!trustedPage(url)) {
          if (Date.now() - Number(message.started_at_ms || Date.now()) > 30000) {
            await report(attemptId, "logout_failed", {
              worker_login_progress: "退出标签页未进入受信任的 ChatGPT 页面，已停止自动退出",
            });
            return;
          }
          await delay(1000);
          continue;
        }
        let result;
        try {
          result = await chrome.scripting.executeScript({
            target: { tabId: surface.tab_id }, func: logoutStep,
          });
        } catch (error) {
          const kind = String(error?.name || "Error").replace(/[^A-Za-z0-9_-]/g, "").slice(0, 32) || "Error";
          await report(attemptId, "logout_failed", {
            worker_login_progress: "无法在登录标签页执行退出脚本（" + kind + "），请检查 Worker 扩展权限或标签页状态",
          });
          return;
        }
        const phase = result?.[0]?.result?.phase || "";
        if (!phase) {
          await report(attemptId, "logout_failed", {
            worker_login_progress: "退出脚本未返回页面状态，已停止自动退出；请检查扩展运行状态",
          });
          return;
        }
        if (phase === "blocked_origin") throw Error("blocked_origin");
        if (phase !== lastPhase || Date.now() - phaseAt > 8000) {
          lastPhase = phase; phaseAt = Date.now();
          await report(attemptId, "logging_out", {
            worker_login_progress: phase === "menu_opened" ? "已打开账户菜单，正在查找退出入口" :
              phase === "logout_clicked" ? "已点击退出，正在验证会话失效" :
              "正在查找 ChatGPT 账户菜单",
          });
        }
        await delay(1200);
      }
      await report(attemptId, "logout_failed", { worker_login_progress: "未能确认退出；请检查 Worker 浏览器并人工处理" });
    } catch (_) {
      await report(attemptId, "logout_failed", { worker_login_progress: "退出流程异常，请人工检查 Worker 浏览器" });
    } finally {
      if (state.active === attemptId) {
        state.active = null; state.kind = null; state.code = null; state.codeAt = 0;
        state.otpUnavailable = false; state.cancelled = false;
      }
    }
  }

  const previous = handleServerMessage;
  handleServerMessage = async message => {
    if (message?.type === "worker.login.logout.v157") {
      const attemptId = String(message.attempt_id || "");
      if (!/^[A-Za-z0-9_-]{12,64}$/.test(attemptId) || state.pendingLogoutAttempt) return;
      if (state.active === attemptId && state.kind === "logout") return;
      state.pendingLogoutAttempt = attemptId;
      const previousTask = state.task;
      if (state.active) state.cancelled = true;
      const task = (async () => {
        // Wait until the previous login has stopped before starting logout.
        if (previousTask) await previousTask.catch(() => {});
        if (state.active) return;
        state.active = attemptId;
        state.kind = "logout";
        state.cancelled = false;
        await logout(message);
      })();
      state.task = task;
      void task.finally(() => {
        if (state.task === task) state.task = null;
        if (state.pendingLogoutAttempt === attemptId) state.pendingLogoutAttempt = null;
      });
      return;
    }
    if (message?.type === "worker.login.cancel.v154") {
      if (state.active === String(message.attempt_id || "")) state.cancelled = true;
      return;
    }
    if (message?.type === "worker.login.totp_unavailable.v154") {
      if (state.active === message.attempt_id) state.otpUnavailable = true;
      return;
    }
    if (message?.type === "worker.login.totp.v154") {
      if (state.active === message.attempt_id && /^\d{6}$/.test(String(message.code || ""))) {
        state.code = String(message.code);
        state.codeAt = Date.now();
      }
      return;
    }
    if (message?.type !== "worker.login.start.v154") return previous(message);
    if (state.active) return;
    state.active = String(message.attempt_id || "");
    state.kind = "login";
    state.cancelled = false;
    const task = automate(message);
    state.task = task;
    void task.finally(() => { if (state.task === task) state.task = null; });
  };
})();