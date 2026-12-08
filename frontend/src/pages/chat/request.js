// Pure helpers that decide what to send for a chat / research / agent / group turn.

const VISION_RE = /vision|\bvl-|vlm|llava|pixtral|gemini|qwen.*vl|moondream/i;
const NON_CHAT_RE = /embed|whisper|tts|guard/i;
const MENTION_RE = /@(?:(agent|skill|tool):)?([A-Za-z][\w-]*)/gi;
const MENTION_STRIP_RE = /@(?:(?:agent|skill|tool):)?[A-Za-z][\w-]*/gi;

const modelKey = (m) => m.id || m.name || '';
const enabled = (a) => a.enabled !== false;

// Switches to a vision-capable model when images are attached to a text-only selection.
export function resolveModel({ images, selectedModel, models, model }) {
  const needsVision = images.length > 0 && (!selectedModel || !VISION_RE.test(modelKey(selectedModel)));
  if (!needsVision) return model;
  const found = models.find((m) => VISION_RE.test(modelKey(m)) && !NON_CHAT_RE.test(modelKey(m)));
  return found?.id || model;
}

export function buildRoleplayPrompt(r) {
  if (!r) return '';
  return `You are ${r.name}. ${r.description || ''} Personality: ${r.personality || 'warm and engaging'}. ${r.background || ''} ${r.motivations || ''} ${r.knowledge_domain || ''} Boundaries: ${r.boundaries || ''} Speaking style: ${r.speaking_style || r.style || ''} Example dialogue: ${r.example_dialogue || ''}. Stay in character, speak in first person, and never describe yourself as an AI.`;
}

// Finds @agent / @skill:name / @tool:name mentions in the user's text.
export function parseMentions(content, agents) {
  const tokens = [...content.matchAll(MENTION_RE)];
  const agentToken = tokens.find(
    (m) => (!m[1] || m[1].toLowerCase() === 'agent') && agents.some((a) => enabled(a) && a.name.toLowerCase() === m[2].toLowerCase()),
  );
  const delegatedAgent = agentToken
    ? agents.find((a) => enabled(a) && a.name.toLowerCase() === agentToken[2].toLowerCase())
    : null;
  const named = (kind) => tokens.filter((m) => m[1]?.toLowerCase() === kind).map((m) => m[2]);
  const routedContent = tokens.length ? content.replace(MENTION_STRIP_RE, '').trim() || 'Help with this request' : content;
  return { delegatedAgent, skillNames: named('skill'), toolNames: named('tool'), routedContent };
}

// System prompt assembled from roleplay character + @skill instructions + @tool hint.
export function buildSkillPrompt({ roleplay, mentions, skills }) {
  const skillInstructions = skills
    .filter((k) => mentions.skillNames.some((n) => n.toLowerCase() === k.name.toLowerCase()))
    .map((k) => k.instructions)
    .filter(Boolean)
    .join('\n\n');
  const toolNote = mentions.toolNames.length
    ? 'Use the available built-in tools where appropriate; the user explicitly requested these tools: ' + mentions.toolNames.join(', ') + '.'
    : '';
  return [buildRoleplayPrompt(roleplay), skillInstructions, toolNote].filter(Boolean).join('\n\n');
}

// Cheap keyword match that picks a specialist agent when one clearly fits the question.
export function autoAgentForQuery(query, agents) {
  const words = query.toLowerCase().match(/[a-z][a-z0-9]{2,}/g) || [];
  let best = null, score = 0, second = 0;
  for (const a of agents) {
    if (!enabled(a)) continue;
    const name = (a.name || '').toLowerCase();
    if (!words.some((w) => name.includes(w))) continue;
    const hay = (name + ' ' + (a.description || '') + ' ' + ((a.config || {}).category || '')).toLowerCase();
    const n = words.reduce((v, w) => v + (name.includes(w) ? 3 : hay.includes(w) ? 1 : 0), 0);
    if (n > score) { second = score; score = n; best = a; }
    else if (n > second) second = n;
  }
  return best && score >= 5 && score >= second * 1.4 ? best : null;
}

const toApiMessage = (m) => ({
  role: m.role,
  content: m.images?.length
    ? [{ type: 'text', text: m.text }, ...m.images.map((url) => ({ type: 'image_url', image_url: { url } }))]
    : m.text,
});

// Chooses endpoint + body. `next` already contains the new user message as its last item.
export function buildRequest({ mode, groupMode, groupAgents, multiMode, agentConfig, skillPrompt, content, prompt, routedContent, next, model, activeModel, depth, conversationId }) {
  const system = skillPrompt ? [{ role: 'system', content: skillPrompt }] : [];
  const history = next.slice(0, -1);
  if (groupMode && groupAgents.length > 0 && mode === 'chat' && !agentConfig) {
    return {
      target: '/v1/groupchat/stream',
      body: {
        message: skillPrompt ? skillPrompt + '\n\n' + content : content,
        history: history.map((m) => ({ role: m.role, name: m.role === 'user' ? 'You' : 'iChat', content: m.text })),
        agent_ids: groupAgents,
        conversation_id: conversationId,
        mode: multiMode,
      },
    };
  }
  if (mode === 'research') {
    return { target: '/v1/research/stream', body: { message: prompt, model, depth, conversation_id: conversationId } };
  }
  if (agentConfig) {
    return {
      target: '/v1/agents/' + agentConfig.id + '/chat',
      body: {
        message: routedContent,
        history: [...system, ...history.map((m) => ({ role: m.role, content: m.text }))],
        conversation_id: conversationId,
        stream: true,
        ...(activeModel === 'auto' ? {} : { model: activeModel }),
      },
    };
  }
  return {
    target: '/v1/chat/completions',
    body: {
      model: activeModel,
      messages: [...system, ...next.map(toApiMessage)],
      stream: true,
      conversation_id: conversationId,
      builtin_tools: ['*'],
      depth,
    },
  };
}

// Turns the typed text + attached files into message content and inline images.
export async function readAttachments(prompt, files) {
  let content = prompt;
  const images = [];
  for (const file of files) {
    if (file.type.startsWith('image/')) {
      images.push(await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result);
        reader.onerror = reject;
        reader.readAsDataURL(file);
      }));
    } else if (file.size <= 200000) {
      content += '\n\n--- file: ' + file.name + ' ---\n' + (await file.text()).slice(0, 20000);
    }
  }
  if (files.length) content += '\n\nAttachments: ' + files.map((f) => f.name).join(', ');
  return { content, images };
}
