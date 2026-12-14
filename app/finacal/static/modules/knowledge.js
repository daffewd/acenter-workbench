'use strict';
import { State } from './state.js';
import { apiGet } from './api.js';
import { loadKnowledge } from './data.js';

export function renderKnowledgeList() {
  const list = document.getElementById('knowledge-list');
  const data = State.knowledge || [];
  if (!data.length) {
    list.innerHTML = '<div class="knowledge-no-result">暂无数据</div>';
    return;
  }
  list.innerHTML = data.map(item => `
    <div class="knowledge-item">
      <div class="knowledge-term">${item.term}</div>
      <span class="knowledge-category">${item.category || '其他'}</span>
      <div class="knowledge-def">${item.definition}</div>
      ${item.formula ? `<div class="knowledge-formula">${item.formula}</div>` : ''}
      <div class="knowledge-usage">💡 ${item.usage || ''}</div>
    </div>
  `).join('');
}

export async function doSearch() {
  const q = document.getElementById('knowledge-search').value.trim();
  await loadKnowledge(q);
  renderKnowledgeList();
}

export async function resetSearch() {
  document.getElementById('knowledge-search').value = '';
  await loadKnowledge();
  renderKnowledgeList();
}
