import { useCallback, useEffect, useState } from 'react';
import { Shell } from './components/Shell';
import { isRouteId, type RouteId } from './lib/nav';
import { AgentApiPage } from './pages/AgentApiPage';
import { AssetsPage } from './pages/AssetsPage';
import { EpisodeDetailPage } from './pages/EpisodeDetailPage';
import { FaceSwapPage } from './pages/FaceSwapPage';
import { ComfyVideoPage } from './pages/ComfyVideoPage';
import { ImagePage } from './pages/ImagePage';
import { JobsPage } from './pages/JobsPage';
import { ModelsRoutesPage } from './pages/ModelsRoutesPage';
import { MusicSfxPage } from './pages/MusicSfxPage';
import { OverviewPage } from './pages/OverviewPage';
import { PromptWorkshopPage } from './pages/PromptWorkshopPage';
import { ReviewCenterPage } from './pages/ReviewCenterPage';
import { ScriptStoryboardPage } from './pages/ScriptStoryboardPage';
import { SeriesPage } from './pages/SeriesPage';
import { SettingsPage } from './pages/SettingsPage';
import { TimelinePage } from './pages/TimelinePage';
import { TrainingSkillPage } from './pages/TrainingSkillPage';
import { VoicePage } from './pages/VoicePage';

type Theme = 'dark' | 'light';

function readRoute(): RouteId {
  const raw = window.location.hash.replace(/^#\/?/, '').split('?')[0];
  return isRouteId(raw) ? raw : 'overview';
}

function readTheme(): Theme {
  try {
    const saved = window.localStorage.getItem('tela-theme');
    if (saved === 'dark' || saved === 'light') return saved;
  } catch {
    /* localStorage 不可用時使用預設深色 */
  }
  return 'dark';
}

export default function App() {
  const [route, setRoute] = useState<RouteId>(readRoute);
  const [theme, setTheme] = useState<Theme>(readTheme);

  useEffect(() => {
    const onHash = () => setRoute(readRoute());
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    try {
      window.localStorage.setItem('tela-theme', theme);
    } catch {
      /* 忽略儲存失敗 */
    }
  }, [theme]);

  const navigate = useCallback((next: RouteId) => {
    if (window.location.hash !== `#/${next}`) {
      window.location.hash = `#/${next}`;
    }
    setRoute(next);
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }, []);

  const toggleTheme = useCallback(() => setTheme((t) => (t === 'dark' ? 'light' : 'dark')), []);

  let page;
  switch (route) {
    case 'overview':
      page = <OverviewPage onNavigate={navigate} />;
      break;
    case 'series':
      page = <SeriesPage onNavigate={navigate} />;
      break;
    case 'script':
      page = <ScriptStoryboardPage onNavigate={navigate} />;
      break;
    case 'episode':
      page = <EpisodeDetailPage onNavigate={navigate} />;
      break;
    case 'prompts':
      page = <PromptWorkshopPage onNavigate={navigate} />;
      break;
    case 'jobs':
      page = <JobsPage onNavigate={navigate} />;
      break;
    case 'review':
      page = <ReviewCenterPage onNavigate={navigate} />;
      break;
    case 'timeline':
      page = <TimelinePage onNavigate={navigate} />;
      break;
    case 'music':
      page = <MusicSfxPage onNavigate={navigate} />;
      break;
    case 'voice':
      page = <VoicePage onNavigate={navigate} />;
      break;
    case 'image':
      page = <ImagePage onNavigate={navigate} />;
      break;
    case 'face-swap':
      page = <FaceSwapPage onNavigate={navigate} />;
      break;
    case 'comfyui-video':
      page = <ComfyVideoPage onNavigate={navigate} />;
      break;
    case 'assets':
      page = <AssetsPage onNavigate={navigate} />;
      break;
    case 'models':
      page = <ModelsRoutesPage onNavigate={navigate} />;
      break;
    case 'agent-api':
      page = <AgentApiPage onNavigate={navigate} />;
      break;
    case 'training':
      page = <TrainingSkillPage onNavigate={navigate} />;
      break;
    case 'settings':
      page = <SettingsPage onNavigate={navigate} />;
      break;
    default:
      page = <OverviewPage onNavigate={navigate} />;
  }

  return (
    <Shell route={route} onNavigate={navigate} theme={theme} onToggleTheme={toggleTheme}>
      {page}
    </Shell>
  );
}
