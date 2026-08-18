import { ChatKit, useChatKit } from "@openai/chatkit-react";

const starterPrompts = [
  "帮我安排明天下午的项目复盘",
  "把下周最重要的三项工作排进日程",
];

export default function App() {
  const chatkit = useChatKit({
    api: {
      url: "/chatkit",
      domainKey: "local-dev",
    },
    history: {
      enabled: true,
      showRename: true,
      showDelete: true,
    },
    startScreen: {
      greeting: "今天想安排什么？",
      prompts: starterPrompts.map((prompt) => ({
        label: prompt,
        prompt,
      })),
    },
    composer: {
      placeholder: "输入你的日程需求…",
      attachments: { enabled: false },
    },
  });

  return (
    <main className="page-shell">
      <section className="chat-frame" aria-label="日程助手对话">
        <ChatKit control={chatkit.control} />
      </section>
    </main>
  );
}
