import { useRef, useState, useEffect } from "react";
import { X, Trash2 } from "lucide-react";
import type { Session } from "./session";

export function Settings({
  session,
  close,
}: {
  session: Session;
  close: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [key, setKey] = useState("");
  const [secretId, setId] = useState("");
  const [secret, setSecret] = useState("");
  const [busy, setBusy] = useState(false);
  const [checking, setChecking] = useState(false);
  const [status, setStatus] = useState("");
  const { deepseek, soe, settings } = session.data;
  useEffect(() => {
    dialog.current?.show();
  }, []);
  async function save(action: string, value = "", id = "") {
    const isDeepSeek = ["deepseek", "test", "clearKey"].includes(action);
    const setPending = isDeepSeek ? setChecking : setBusy;
    setPending(true);
    setStatus("");
    try {
      await session.configure(action, value, id);
      if (action === "deepseek" || action === "clearKey") setKey("");
      if (action === "soe" || action === "clearSoe") {
        setSecret("");
        setId("");
      }
      if (action === "deepseek" && dialog.current?.open) close();
      else setStatus(action === "test" ? "连接成功" : "设置已更新");
    } catch (e) {
      setStatus(String(e));
    } finally {
      setPending(false);
    }
  }
  return (
    <dialog
      ref={dialog}
      aria-label="练习设置"
      closedby="closerequest"
      onCancel={(e) => {
        e.preventDefault();
        if (!busy) close();
      }}
    >
      <header>
        <h2>练习设置</h2>
        <button aria-label="关闭设置" disabled={busy} onClick={close}>
          <X />
        </button>
      </header>
      <fieldset disabled={busy}>
        <label>
          英语水平
          <select
            value={settings.level}
            onChange={(e) => void save("level", e.target.value)}
          >
            <option value="A1">初级 A1–A2</option>
            <option value="B1">中级 B1–B2</option>
            <option value="C1">高级 C1–C2</option>
          </select>
        </label>
        <label>
          <input
            type="checkbox"
            checked={settings.english}
            onChange={(e) => void save("english", String(e.target.checked))}
          />
          始终显示 Mia 的英文原文
        </label>
        <fieldset disabled={checking}>
          <h3>DeepSeek {deepseek && <small>已配置</small>}</h3>
          <p>
            对话、语言评分和按需翻译会分别发送所需的文字、转写和必要上下文至
            DeepSeek，可能分别计费。密钥保存在 Windows 凭据管理器。
          </p>
          <input
            type="password"
            autoComplete="off"
            aria-label="DeepSeek API Key"
            placeholder={deepseek ? "输入新的 API Key" : "DeepSeek API Key"}
            value={key}
            onChange={(e) => setKey(e.target.value)}
          />
          <div className="row">
            <button
              className="primary"
              disabled={!key.trim()}
              onClick={() => void save("deepseek", key)}
            >
              验证并保存
            </button>
            {deepseek && (
              <>
                <button onClick={() => void save("test")}>测试连接</button>
                <button onClick={() => void save("clearKey")}>清除密钥</button>
              </>
            )}
          </div>
          {checking && <small>正在检查 DeepSeek…</small>}
        </fieldset>
        <details>
          <summary>
            腾讯云口语评测 {settings.consent ? "· 已启用" : "· 未启用"}
          </summary>
          <p>
            开启后，仅将之后发送且检测到人声的录音上传到腾讯云进行英语自由说评测，由你的账号付费。保存或更换凭据后需单独开启。
          </p>
          <input
            type="password"
            autoComplete="off"
            placeholder="SecretId"
            value={secretId}
            onChange={(e) => setId(e.target.value)}
          />
          <input
            type="password"
            autoComplete="off"
            placeholder="SecretKey"
            value={secret}
            onChange={(e) => setSecret(e.target.value)}
          />
          <div className="row">
            <button
              disabled={!secret.trim() || !secretId.trim()}
              onClick={() => void save("soe", secret, secretId)}
            >
              保存凭据
            </button>
            {soe && (
              <>
                <button
                  className="primary"
                  onClick={() =>
                    void save(settings.consent ? "disable" : "enable")
                  }
                >
                  {settings.consent ? "停用评测" : "开启评测"}
                </button>
                <button onClick={() => void save("clearSoe")}>清除凭据</button>
              </>
            )}
          </div>
        </details>
        <p>
          已发送的消息、音频、转写、翻译和评分保存在本机，直到右键删除或清空。外部数据按服务商条款保留与删除。
        </p>
        <button
          className="danger"
          onClick={() => {
            if (
              confirm(
                "清空本机全部聊天、录音、转写、回复音频、翻译和评分？此操作无法撤销。",
              )
            ) {
              session.remove(null);
              close();
            }
          }}
        >
          <Trash2 />
          清空聊天记录
        </button>
      </fieldset>
      <div role="status">{busy ? "正在处理…" : status}</div>
    </dialog>
  );
}
