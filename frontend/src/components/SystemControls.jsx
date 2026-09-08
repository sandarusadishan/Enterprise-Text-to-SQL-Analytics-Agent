import React, { useState } from 'react';
import axios from 'axios';
import { Trash2, RefreshCw } from 'lucide-react';

export default function SystemControls({ showSettings, onClose, onResetSessions, apiBase }) {
  if (!showSettings) return null;

  const [apiKeyInput, setApiKeyInput] = useState(() => localStorage.getItem('backend_api_key') || '');

  const handleSaveApiKey = () => {
    localStorage.setItem('backend_api_key', apiKeyInput.trim());
    alert('Backend API Key saved successfully! Reloading...');
    window.location.reload();
  };

  const handleClearCache = () => {
    // Clear actual local storage settings
    localStorage.removeItem('pinnedSessions');
    localStorage.removeItem('theme');
    localStorage.removeItem('owner_id');
    localStorage.removeItem('backend_api_key');
    alert('Local cache and configuration settings cleared successfully! Reloading...');
    window.location.reload();
  };

  return (
    <div className="popover-backdrop" onClick={onClose}>
      <div className="popover-modal" onClick={(e) => e.stopPropagation()}>
        <div className="popover-title">System Controls</div>
        
        <button className="popover-btn reset" onClick={onResetSessions}>
          <Trash2 size={16} />
          Reset Database Sessions
        </button>
        
        <button className="popover-btn" onClick={handleClearCache}>
          <RefreshCw size={16} />
          Clear Local Cache
        </button>

        <div className="popover-info-box" style={{ marginTop: '12px' }}>
          <div className="popover-info-title">API Authentication</div>
          <div style={{ fontSize: '11px', color: 'var(--text-muted)', marginBottom: '6px' }}>
            Enter your backend API access token:
          </div>
          <input 
            type="password" 
            value={apiKeyInput} 
            onChange={(e) => setApiKeyInput(e.target.value)}
            placeholder="X-API-Key"
            style={{
              width: '100%',
              padding: '8px',
              borderRadius: '4px',
              border: '1px solid var(--border-color)',
              backgroundColor: 'var(--bg-main)',
              color: 'var(--text-main)',
              fontSize: '13px',
              marginBottom: '8px',
              boxSizing: 'border-box'
            }}
          />
          <button className="popover-btn" onClick={handleSaveApiKey} style={{ width: '100%' }}>
            Save API Key
          </button>
        </div>

        <div className="popover-info-box" style={{ marginTop: '12px' }}>
          <div className="popover-info-title">System Configuration</div>
          <div><b>Model:</b> groq/compound</div>
          <div><b>Engine:</b> LangGraph Stateful Agent</div>
          <div><b>Database:</b> SQLite company_sales.db</div>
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
