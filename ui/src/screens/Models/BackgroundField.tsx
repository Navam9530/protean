/** The agreement OpenAI's terms ask an app to make sure of before it uses a ChatGPT plan on its own: whether
 * runs that nobody is watching (jobs, hooks) may use it. Off unless the person turns it on. */
export default function BackgroundField({ checked, onChange }: { checked: boolean; onChange: (on: boolean) => void }) {
  return (
    <div className="field">
      <label className="check">
        <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} />
        <span>Let runs in the background use this plan</span>
      </label>
      <span className="hint">Jobs and hooks that run while you are away would use your ChatGPT plan, and OpenAI asks for your agreement to that. Leave it off to use the plan only for what you start yourself.</span>
    </div>
  );
}
