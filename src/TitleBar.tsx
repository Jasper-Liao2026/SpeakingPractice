import { useEffect, useState } from "react";
import { isTauri } from "@tauri-apps/api/core";
import { getCurrentWindow } from "@tauri-apps/api/window";
import { PanelLeft } from "lucide-react";

type Props = {
  expanded: boolean;
  toggle: () => void;
  onError: (error: unknown) => void;
};

const appWindow = isTauri() ? getCurrentWindow() : null;

export function TitleBar({ expanded, toggle, onError }: Props) {
  const [maximized, setMaximized] = useState(false);
  const sidebarLabel = expanded ? "收起侧栏" : "展开侧栏";
  const sizeLabel = maximized ? "还原" : "最大化";

  useEffect(() => {
    const sync = () => {
      void appWindow?.isMaximized().then(setMaximized).catch(onError);
    };
    sync();
    window.addEventListener("resize", sync);
    return () => window.removeEventListener("resize", sync);
  }, [onError]);

  return (
    <div className="titlebar" data-tauri-drag-region="deep">
      <button
        className="sidebar-toggle"
        aria-label={sidebarLabel}
        title={sidebarLabel}
        aria-controls="sidebar"
        aria-expanded={expanded}
        onClick={toggle}
      >
        <PanelLeft />
      </button>
      <h1>口语练习</h1>
      <button
        aria-label="最小化"
        title="最小化"
        onClick={() => void appWindow?.minimize().catch(onError)}
      >
        &#xE921;
      </button>
      <button
        aria-label={sizeLabel}
        title={sizeLabel}
        onClick={() => void appWindow?.toggleMaximize().catch(onError)}
      >
        {maximized ? "\uE923" : "\uE922"}
      </button>
      <button
        className="close-window"
        aria-label="关闭窗口"
        title="关闭"
        onClick={() => void appWindow?.close().catch(onError)}
      >
        &#xE8BB;
      </button>
    </div>
  );
}
