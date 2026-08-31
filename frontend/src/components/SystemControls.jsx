import React from 'react';
import { Trash2 } from 'lucide-react';

export default function SystemControls({ showSettings, onClose, onResetSessions, apiBase }) {
  if (!showSettings) return null;

  return (
    <div className="popover-backdrop" onClick={onClose}>
      <div className="popover-modal" onClick={(e) => e.stopPropagation()}>
        <div className="popover-title">System Controls</div>
        
        <button className="popover-btn reset" onClick={onResetSessions}>
          <Trash2 size={16} />
          Reset Database Sessions
        </button>

        <div className="popover-info-box">
          <div className="popover-info-title">System Configuration</div>
          <div><b>Model:</b> groq/compound</div>
          <div><b>Engine:</b> LangGraph Stateful Agent</div>
          <div><b>Database:</b> SQLite enterprise_data.db</div>
        </div>

        <button 
          className="popover-btn" 
          style={{ marginTop: '16px', backgroundColor: 'var(--border-color)', color: 'var(--text-main)' }}
          onClick={onClose}
        >
          Close Controls
        </button>
      </div>
    </div>
  );
}
