import { useEffect } from "react";
import { useStore } from "./state/store";
import { useProfile } from "./state/profile";
import Families from "./screens/Families/Families";
import Models from "./screens/Models/Models";
import FamilyCreation from "./screens/FamilyCreation/FamilyCreation";
import Sidebar from "./components/Sidebar";
import Onboarding from "./components/Onboarding";
import MarketplaceDrawer from "./components/MarketplaceDrawer";
import Toast from "./components/Toast";
import { useMarketplace } from "./state/marketplace";
import { useView } from "./state/view";

export default function App() {
  const editing = useStore((s) => s.draft !== null);
  const tab = useView((v) => v.tab);
  const target = useMarketplace((m) => m.target);
  const closeMarketplace = useMarketplace((m) => m.close);
  const { loaded, loadError, load, source, authOpen } = useProfile();
  const refresh = useStore((s) => s.refresh);
  useEffect(() => { void load(); }, [load]);
  // once the profile is known, and again when who is signed in changes: what may be published depends on it
  useEffect(() => { if (loaded) void refresh(); }, [refresh, loaded, source]);

  // The import menu belongs to the screen it was opened from: "import a family" to the home screen, "import under an agent"
  // to the canvas. When the screen changes under it (a family is opened, or the person goes back), it closes.
  const marketplaceOpen = target !== null && (target.kind === "agent") === editing && (editing || tab === "families");
  useEffect(() => { if (target && !marketplaceOpen) closeMarketplace(); }, [target, marketplaceOpen, closeMarketplace]); // forget it, so it does not come back
  if (!loaded) return <div className="boot">{loadError ?? "Loading…"}</div>;
  const showAuth = source === null || authOpen;
  return (
    <div className="shell">
      <Sidebar />
      <main className="main">{editing ? <FamilyCreation /> : tab === "models" ? <Models /> : <Families />}</main>
      {marketplaceOpen && <MarketplaceDrawer />}
      {showAuth && <Onboarding />}
      <Toast />
    </div>
  );
}
