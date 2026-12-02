import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Bell,
  Blocks,
  Cable,
  ChevronDown,
  Clapperboard,
  Code2,
  FolderPlus,
  Languages,
  Library,
  LoaderCircle,
  Menu,
  Monitor,
  PanelLeftClose,
  PanelLeftOpen,
  Presentation,
  Search,
  Settings as SettingsIcon,
  Sparkles,
  SquarePen,
  TerminalSquare,
  X,
} from 'lucide-react';
import { ConnectorsWorkspace } from './ConnectorsWorkspace';
import { KernelWorkspace } from './KernelWorkspace';
import { LibraryWorkspace } from './LibraryWorkspace';
import { ProjectsWorkspace } from './ProjectsWorkspace';
import { SettingsWorkspace } from './SettingsWorkspace';
import { SkillsWorkspace } from './SkillsWorkspace';
import { StatusBadge } from './StatusBadge';
import { StudioWorkspace } from './StudioWorkspace';
import { capabilityMatrix, nameOf } from './capabilities';
import {
  authUrl,
  opsUrl,
  requestJson,
  type ConnectionState,
  type Language,
  type StudioSession,
  type StudioStatus,
} from './integrations';

type Section = 'tasks' | 'projects' | 'library' | 'skills' | 'connectors' | 'settings';
type TasksTab = 'studio' | 'kernel';

const copyByLanguage = {
  ar: {
    assistant: 'Celia',
    workspace: 'مساحة العمل',
    tasks: 'المهام',
    projects: 'المشاريع',
    library: 'المكتبة',
    skills: 'المهارات',
    connectors: 'الموصلات',
    settings: 'الإعدادات والحوكمة',
    console: 'لوحة التشغيل',
    newTask: 'مهمة جديدة',
    quickSearch: 'بحث سريع في المهام والقدرات',
    searchPlaceholder: 'ابحث في المهام، الأقسام، أو خريطة القدرات…',
    searchEmpty: 'لا توجد نتائج مطابقة.',
    myCelia: 'مساحة Celia',
    pluginsSkills: 'المهارات والإضافات',
    automationsConnectors: 'الأتمتة والموصلات',
    computersKernel: 'الحواسيب · النواة المحلية',
    explore: 'استكشاف',
    exploreWebsites: 'مواقع وواجهات',
    exploreSlides: 'عروض تقديمية',
    exploreVideo: 'فيديو',
    badgePlannedShort: 'مخطّط',
    badgePartialShort: 'جزئي',
    newProjectMap: 'مشروع جديد · خريطة القدرات',
    noSavedTasks: 'لا توجد جلسات محفوظة حالياً',
    operatorLabel: 'مشغّل CELIA.SH',
    collapseSidebar: 'طي الشريط الجانبي',
    expandSidebar: 'فتح الشريط الجانبي',
    modeStudio: 'Celia 2.0 · Studio',
    modeKernel: 'Celia 2.0 · Local Kernel',
    modeStudioDesc: 'جلسات Agent Studio وبث SSE والموافقات',
    modeKernelDesc: 'تنفيذ حتمي معزول عبر Live Agent',
    planFreeZero: 'حد $0',
    planGovernance: 'الحوكمة',
    verifiedBadgeHint: 'أدلة موثّقة في ذاكرة L1 من /v1/studio/status (وليس رصيداً افتراضياً)',
    approvalsBell: 'مراجعة الموافقات المعلّقة',
    connected: 'متصل',
    offline: 'غير متصل',
    checkingConnection: 'جارٍ التحقق…',
    studioConnected: 'Agent Studio متصل',
    studioOffline: 'Agent Studio غير متاح',
    hubConnected: 'Connectors Hub متصل',
    hubOffline: 'Connectors Hub غير متاح',
    libraryConnected: 'المكتبة متصلة',
    libraryOffline: 'المكتبة غير متاحة',
    switchLanguage: 'English',
  },
  en: {
    assistant: 'Celia',
    workspace: 'Workspace',
    tasks: 'Tasks',
    projects: 'Projects',
    library: 'Library',
    skills: 'Plugins & Skills',
    connectors: 'Automations & Connectors',
    settings: 'Settings & Governance',
    console: 'Operations HUD',
    newTask: 'New task',
    quickSearch: 'Quick search tasks & capabilities',
    searchPlaceholder: 'Search tasks, workspace sections, or capabilities…',
    searchEmpty: 'No matching items.',
    myCelia: 'My Celia',
    pluginsSkills: 'Plugins & Skills',
    automationsConnectors: 'Automations',
    computersKernel: 'Computers',
    explore: 'Explore',
    exploreWebsites: 'Websites',
    exploreSlides: 'Slides',
    exploreVideo: 'Video',
    badgePlannedShort: 'Planned',
    badgePartialShort: 'Partial',
    newProjectMap: 'New project',
    noSavedTasks: 'No live sessions yet',
    operatorLabel: 'CELIA.SH Operator',
    collapseSidebar: 'Collapse sidebar',
    expandSidebar: 'Expand sidebar',
    modeStudio: 'Celia 2.0 Lite',
    modeKernel: 'Celia 2.0 Kernel',
    modeStudioDesc: 'Agent Studio sessions, SSE stream & approvals',
    modeKernelDesc: 'Deterministic zero-dep local sandbox',
    planFreeZero: '$0 Guard',
    planGovernance: 'Governance',
    verifiedBadgeHint: 'Verified artifacts in L1 memory from /v1/studio/status (never fake credits)',
    approvalsBell: 'Inspect pending approvals',
    connected: 'Connected',
    offline: 'Offline',
    checkingConnection: 'Checking…',
    studioConnected: 'Agent Studio connected',
    studioOffline: 'Agent Studio offline',
    hubConnected: 'Connectors Hub connected',
    hubOffline: 'Connectors Hub offline',
    libraryConnected: 'Library connected',
    libraryOffline: 'Library offline',
    switchLanguage: 'العربية',
  },
} as const;

function languageFromStorage(): Language {
  try {
    return localStorage.getItem('ai2027-workspace-language') === 'en' ? 'en' : 'ar';
  } catch {
    return 'ar';
  }
}

function sidebarCollapsedFromStorage(): boolean {
  try {
    return localStorage.getItem('ai2027-sidebar-collapsed') === '1';
  } catch {
    return false;
  }
}

/** Native, zero-external-link CELIA.SH mark. */
function CeliaMark({ size = 26 }: { size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 40 40"
      fill="none"
      role="img"
      aria-label="CELIA.SH"
      xmlns="http://www.w3.org/2000/svg"
    >
      <rect x="2.5" y="2.5" width="35" height="35" rx="10" fill="#232323" stroke="rgba(255,255,255,0.14)" />
      <path d="M26.5 14.5a9.5 9.5 0 1 0 2.2 7" stroke="#f3f3f2" strokeWidth="3.1" strokeLinecap="round" fill="none" />
      <circle cx="29" cy="21.5" r="2.4" fill="#7ee6a3" />
    </svg>
  );
}

function WorkspaceApp() {
  const [lang, setLang] = useState<Language>(languageFromStorage);
  const t = copyByLanguage[lang];
  const direction = lang === 'ar' ? 'rtl' : 'ltr';
  const [activeSection, setActiveSection] = useState<Section>('tasks');
  const [tasksTab, setTasksTab] = useState<TasksTab>('studio');
  const [sidebarCollapsed, setSidebarCollapsed] = useState<boolean>(sidebarCollapsedFromStorage);
  const [modeMenuOpen, setModeMenuOpen] = useState(false);
  const [searchOpen, setSearchOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState('');
  const [pageConnection, setPageConnection] = useState<ConnectionState>('checking');
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const [tasksResetKey, setTasksResetKey] = useState(0);
  const [openApprovalsSignal, setOpenApprovalsSignal] = useState(0);
  const [sessionSelection, setSessionSelection] = useState<{ id: string; seq: number } | null>(null);
  const [sidebarSessions, setSidebarSessions] = useState<StudioSession[]>([]);
  const [activeSidebarSessionId, setActiveSidebarSessionId] = useState<string | null>(null);
  const [studioStatus, setStudioStatus] = useState<StudioStatus | null>(null);
  const modePickerRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    document.documentElement.lang = lang;
    document.documentElement.dir = direction;
    document.title = lang === 'ar' ? 'CELIA.SH 2027 · مساحة العمل' : 'CELIA.SH 2027 · Workspace';
    try {
      localStorage.setItem('ai2027-workspace-language', lang);
    } catch {
      // Continues cleanly if storage is blocked.
    }
  }, [lang, direction]);

  useEffect(() => {
    try {
      localStorage.setItem('ai2027-sidebar-collapsed', sidebarCollapsed ? '1' : '0');
    } catch {
      // Ignore storage write errors.
    }
  }, [sidebarCollapsed]);

  useEffect(() => {
    if (activeSection === 'projects' || activeSection === 'skills') {
      setPageConnection('online');
    }
  }, [activeSection]);

  useEffect(() => {
    if (!modeMenuOpen) return;
    const onPointerDown = (event: PointerEvent) => {
      if (modePickerRef.current && !modePickerRef.current.contains(event.target as Node)) {
        setModeMenuOpen(false);
      }
    };
    window.addEventListener('pointerdown', onPointerDown);
    return () => window.removeEventListener('pointerdown', onPointerDown);
  }, [modeMenuOpen]);

  const startNewTask = useCallback(() => {
    setSessionSelection(null);
    setActiveSection('tasks');
    setTasksTab('studio');
    setTasksResetKey((current) => current + 1);
    setMobileMenuOpen(false);
    setSearchOpen(false);
  }, []);

  useEffect(() => {
    const onShortcut = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        setSearchOpen((current) => !current);
      } else if (event.key === 'Escape') {
        setSearchOpen(false);
        setModeMenuOpen(false);
      }
    };
    window.addEventListener('keydown', onShortcut);
    return () => window.removeEventListener('keydown', onShortcut);
  }, []);

  const openSessionFromHistory = useCallback((sessionId: string) => {
    setSessionSelection((prev) => ({ id: sessionId, seq: (prev?.seq ?? 0) + 1 }));
    setActiveSection('tasks');
    setTasksTab('studio');
    setMobileMenuOpen(false);
    setSearchOpen(false);
  }, []);

  const handleSessionsSync = useCallback((sessions: StudioSession[], selectedId: string | null) => {
    setSidebarSessions(sessions);
    setActiveSidebarSessionId(selectedId);
  }, []);

  const navigateSection = useCallback((section: Section) => {
    setActiveSection(section);
    setMobileMenuOpen(false);
    setSearchOpen(false);
  }, []);

  const openKernelMode = useCallback(() => {
    setActiveSection('tasks');
    setTasksTab('kernel');
    setModeMenuOpen(false);
    setMobileMenuOpen(false);
    setSearchOpen(false);
  }, []);

  const openStudioMode = useCallback(() => {
    setActiveSection('tasks');
    setTasksTab('studio');
    setModeMenuOpen(false);
    setMobileMenuOpen(false);
  }, []);

  const openPendingApprovals = useCallback(() => {
    setActiveSection('tasks');
    setTasksTab('studio');
    setOpenApprovalsSignal((c) => c + 1);
    setMobileMenuOpen(false);
    setSearchOpen(false);
  }, []);

  const connectionLabel = (): string => {
    if (pageConnection === 'checking') return t.checkingConnection;
    const online = pageConnection === 'online';
    switch (activeSection) {
      case 'tasks':
        return online ? t.studioConnected : t.studioOffline;
      case 'connectors':
        return online ? t.hubConnected : t.hubOffline;
      case 'library':
        return online ? t.libraryConnected : t.libraryOffline;
      default:
        return online ? t.connected : t.offline;
    }
  };

  const sectionTitleMap: Record<Section, string> = {
    tasks: tasksTab === 'studio' ? t.modeStudio : t.modeKernel,
    projects: t.projects,
    library: t.library,
    skills: t.skills,
    connectors: t.connectors,
    settings: t.settings,
  };

  const filteredSearchResults = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    const matchingSessions = sidebarSessions.filter(
      (s) => !q || (s.title || '').toLowerCase().includes(q) || s.task.toLowerCase().includes(q),
    );
    const matchingCapabilities = capabilityMatrix.capabilities.filter(
      (c) => !q || c.name_en.toLowerCase().includes(q) || c.name_ar.includes(q) || c.id.toLowerCase().includes(q),
    );
    return {
      sessions: matchingSessions.slice(0, 6),
      capabilities: matchingCapabilities.slice(0, 6),
    };
  }, [searchQuery, sidebarSessions]);

  const pendingApprovalsCount = studioStatus?.pending_approvals ?? 0;
  const verifiedArtifactsCount = studioStatus?.memory.verified_artifacts ?? null;

  return (
    <div className={`app-frame spatial-shell ${sidebarCollapsed ? 'is-sidebar-collapsed' : ''}`} dir={direction}>
      {mobileMenuOpen && <button className="mobile-scrim" aria-label="Close menu" onClick={() => setMobileMenuOpen(false)} />}

      {searchOpen && (
        <div className="spatial-modal-backdrop" role="presentation" onClick={() => setSearchOpen(false)}>
          <div
            className="spatial-modal quick-search-modal"
            role="dialog"
            aria-modal="true"
            aria-label={t.quickSearch}
            onClick={(event) => event.stopPropagation()}
          >
            <div className="quick-search-input-row">
              <Search size={16} />
              <input
                type="search"
                dir="auto"
                autoFocus
                value={searchQuery}
                onChange={(event) => setSearchQuery(event.target.value)}
                placeholder={t.searchPlaceholder}
              />
              <button type="button" className="icon-button" onClick={() => setSearchOpen(false)} aria-label="Close">
                <X size={15} />
              </button>
            </div>
            <div className="quick-search-body">
              <div className="quick-search-group">
                <span className="quick-search-label">{t.workspace}</span>
                <button type="button" className="quick-search-item" onClick={startNewTask}>
                  <SquarePen size={14} /><span>{t.newTask}</span>
                </button>
                <button type="button" className="quick-search-item" onClick={() => navigateSection('library')}>
                  <Library size={14} /><span>{t.library}</span>
                </button>
                <button type="button" className="quick-search-item" onClick={() => navigateSection('connectors')}>
                  <Cable size={14} /><span>{t.connectors}</span>
                </button>
                <button type="button" className="quick-search-item" onClick={() => navigateSection('projects')}>
                  <FolderPlus size={14} /><span>{t.projects}</span>
                </button>
              </div>

              {filteredSearchResults.sessions.length > 0 && (
                <div className="quick-search-group">
                  <span className="quick-search-label">{t.tasks}</span>
                  {filteredSearchResults.sessions.map((session) => (
                    <button
                      key={session.session_id}
                      type="button"
                      className="quick-search-item"
                      onClick={() => openSessionFromHistory(session.session_id)}
                    >
                      <Sparkles size={14} />
                      <span dir="auto" className="quick-search-text">{session.title || session.session_id}</span>
                    </button>
                  ))}
                </div>
              )}

              <div className="quick-search-group">
                <span className="quick-search-label">{t.explore}</span>
                {filteredSearchResults.capabilities.length === 0 ? (
                  <p className="quick-search-empty">{t.searchEmpty}</p>
                ) : (
                  filteredSearchResults.capabilities.map((cap) => (
                    <button key={cap.id} type="button" className="quick-search-item" onClick={() => navigateSection('projects')}>
                      <span dir="auto" className="quick-search-text">{nameOf(cap, lang)}</span>
                      <StatusBadge status={cap.status} lang={lang} />
                    </button>
                  ))
                )}
              </div>
            </div>
          </div>
        </div>
      )}

      <aside className={`sidebar spatial-sidebar ${mobileMenuOpen ? 'sidebar-open' : ''}`}>
        <div className="spatial-sidebar-header">
          <button type="button" className="spatial-brand-btn" onClick={startNewTask}>
            <CeliaMark size={26} />
            <span className="spatial-brand-word" dir="ltr">celia<span>.sh</span></span>
          </button>
          <div className="spatial-sidebar-tools">
            <button
              type="button"
              className="spatial-header-icon"
              onClick={() => setSearchOpen(true)}
              title={`${t.quickSearch} (Ctrl+K)`}
              aria-label={t.quickSearch}
            >
              <Search size={15} />
            </button>
            <button
              type="button"
              className="spatial-header-icon desktop-collapse-btn"
              onClick={() => setSidebarCollapsed(true)}
              title={t.collapseSidebar}
              aria-label={t.collapseSidebar}
            >
              <PanelLeftClose size={15} />
            </button>
            <button
              type="button"
              className="spatial-header-icon mobile-close"
              aria-label="Close menu"
              onClick={() => setMobileMenuOpen(false)}
            >
              <X size={16} />
            </button>
          </div>
        </div>

        <div className="spatial-sidebar-scroll">
          <div className="spatial-nav-group">
            <button
              type="button"
              className={`spatial-nav-item ${activeSection === 'tasks' && tasksTab === 'studio' && !activeSidebarSessionId ? 'active' : ''}`}
              onClick={startNewTask}
            >
              <SquarePen size={15} /><span>{t.newTask}</span>
            </button>
            <button
              type="button"
              className={`spatial-nav-item ${activeSection === 'library' ? 'active' : ''}`}
              onClick={() => navigateSection('library')}
            >
              <Library size={15} /><span>{t.library}</span>
            </button>
          </div>

          <div className="spatial-group-heading">{t.myCelia}</div>
          <nav className="spatial-nav-group" aria-label={t.myCelia}>
            <button
              type="button"
              className={`spatial-nav-item ${activeSection === 'skills' ? 'active' : ''}`}
              onClick={() => navigateSection('skills')}
            >
              <Blocks size={15} /><span>{t.pluginsSkills}</span>
            </button>
            <button
              type="button"
              className={`spatial-nav-item ${activeSection === 'connectors' ? 'active' : ''}`}
              onClick={() => navigateSection('connectors')}
            >
              <Cable size={15} /><span>{t.automationsConnectors}</span>
            </button>
            <button
              type="button"
              className={`spatial-nav-item ${activeSection === 'tasks' && tasksTab === 'kernel' ? 'active' : ''}`}
              onClick={openKernelMode}
            >
              <Monitor size={15} /><span>{t.computersKernel}</span>
            </button>
            <button
              type="button"
              className={`spatial-nav-item ${activeSection === 'settings' ? 'active' : ''}`}
              onClick={() => navigateSection('settings')}
            >
              <SettingsIcon size={15} /><span>{t.settings}</span>
            </button>
          </nav>

          <div className="spatial-group-heading">{t.explore}</div>
          <div className="spatial-nav-group">
            <button type="button" className="spatial-nav-item" onClick={() => navigateSection('projects')}>
              <Code2 size={15} /><span>{t.exploreWebsites}</span>
              <span className="spatial-tag tag-subtle">{t.badgePartialShort}</span>
            </button>
            <button type="button" className="spatial-nav-item" onClick={() => navigateSection('projects')}>
              <Presentation size={15} /><span>{t.exploreSlides}</span>
              <span className="spatial-tag tag-subtle">{t.badgePlannedShort}</span>
            </button>
            <button type="button" className="spatial-nav-item" onClick={() => navigateSection('projects')}>
              <Clapperboard size={15} /><span>{t.exploreVideo}</span>
              <span className="spatial-tag tag-blue">{t.badgePlannedShort}</span>
            </button>
          </div>

          <div className="spatial-group-heading">{t.projects}</div>
          <div className="spatial-nav-group">
            <button
              type="button"
              className={`spatial-nav-item ${activeSection === 'projects' ? 'active' : ''}`}
              onClick={() => navigateSection('projects')}
            >
              <FolderPlus size={15} /><span>{t.newProjectMap}</span>
            </button>
          </div>

          <div className="spatial-group-heading">{t.tasks}</div>
          <div className="spatial-tasks-list" role="list" aria-label={t.tasks}>
            {sidebarSessions.length === 0 ? (
              <div className="spatial-tasks-empty">{t.noSavedTasks}</div>
            ) : (
              sidebarSessions.slice(0, 14).map((session) => {
                const isRunning = session.status === 'running';
                const isSelected =
                  activeSection === 'tasks' && tasksTab === 'studio' && activeSidebarSessionId === session.session_id;
                return (
                  <button
                    key={session.session_id}
                    type="button"
                    role="listitem"
                    className={`spatial-task-row ${isSelected ? 'active' : ''}`}
                    onClick={() => openSessionFromHistory(session.session_id)}
                    title={session.title || session.task}
                  >
                    <span className="spatial-task-title" dir="auto">{session.title || session.task || session.session_id}</span>
                    {isRunning ? (
                      <LoaderCircle size={13} className="spin spatial-task-ring" />
                    ) : (
                      <span className={`spatial-task-dot dot-${session.status}`} />
                    )}
                  </button>
                );
              })
            )}
          </div>
        </div>

        <div className="spatial-sidebar-footer">
          <div className="spatial-profile-info">
            <span className="spatial-avatar" aria-hidden="true">C</span>
            <div className="spatial-profile-copy">
              <strong dir="auto">{t.operatorLabel}</strong>
              <span className={`spatial-conn-line ${pageConnection === 'online' ? 'is-online' : pageConnection === 'checking' ? 'is-checking' : 'is-offline'}`}>
                <i />{connectionLabel()}
              </span>
            </div>
          </div>
          <div className="spatial-footer-icons">
            <a className="spatial-header-icon" href={opsUrl('/')} title={t.console} aria-label={t.console} onClick={() => setMobileMenuOpen(false)}>
              <TerminalSquare size={15} />
            </a>
            <button
              type="button"
              className="spatial-header-icon spatial-bell-btn"
              onClick={openPendingApprovals}
              title={t.approvalsBell}
              aria-label={t.approvalsBell}
            >
              <Bell size={15} />
              {pendingApprovalsCount > 0 && <span className="spatial-bell-badge">{pendingApprovalsCount}</span>}
            </button>
          </div>
        </div>
      </aside>

      <main className="main-area spatial-main">
        <header className="spatial-topbar">
          <div className="spatial-topbar-start">
            <button
              type="button"
              className="spatial-header-icon mobile-menu-button"
              aria-label="Open menu"
              onClick={() => setMobileMenuOpen(true)}
            >
              <Menu size={18} />
            </button>
            {sidebarCollapsed && (
              <button
                type="button"
                className="spatial-header-icon"
                onClick={() => setSidebarCollapsed(false)}
                title={t.expandSidebar}
                aria-label={t.expandSidebar}
              >
                <PanelLeftOpen size={16} />
              </button>
            )}

            <div className="spatial-mode-picker" ref={modePickerRef}>
              <button
                type="button"
                className="spatial-mode-trigger"
                aria-expanded={modeMenuOpen}
                onClick={() => setModeMenuOpen((current) => !current)}
              >
                <span>{sectionTitleMap[activeSection]}</span>
                <ChevronDown size={14} />
              </button>
              {modeMenuOpen && (
                <div className="spatial-mode-dropdown" role="menu">
                  <button
                    type="button"
                    role="menuitem"
                    className={`spatial-mode-option ${activeSection === 'tasks' && tasksTab === 'studio' ? 'is-selected' : ''}`}
                    onClick={openStudioMode}
                  >
                    <div><strong>{t.modeStudio}</strong><small>{t.modeStudioDesc}</small></div>
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    className={`spatial-mode-option ${activeSection === 'tasks' && tasksTab === 'kernel' ? 'is-selected' : ''}`}
                    onClick={openKernelMode}
                  >
                    <div><strong>{t.modeKernel}</strong><small>{t.modeKernelDesc}</small></div>
                  </button>
                </div>
              )}
            </div>
          </div>

          <div className="spatial-topbar-end">
            <div className="spatial-plan-capsule">
              <span className="plan-tier-text">{t.planFreeZero}</span>
              <span className="plan-divider" aria-hidden="true" />
              <button type="button" className="plan-upgrade-link" onClick={() => navigateSection('settings')}>
                {t.planGovernance}
              </button>
            </div>

            <button
              type="button"
              className="spatial-credits-pill"
              onClick={() => navigateSection('library')}
              title={t.verifiedBadgeHint}
            >
              <Sparkles size={13} />
              <span dir="ltr">{verifiedArtifactsCount !== null ? verifiedArtifactsCount : '$0'}</span>
            </button>

            <button
              type="button"
              className="spatial-lang-pill"
              onClick={() => setLang((c) => (c === 'ar' ? 'en' : 'ar'))}
              aria-label={t.switchLanguage}
            >
              <Languages size={14} /><span>{t.switchLanguage}</span>
            </button>
          </div>
        </header>

        <div className="page-view-shell">
          <div hidden={activeSection !== 'tasks'}>
            {tasksTab === 'studio' ? (
              <StudioWorkspace
                lang={lang}
                resetKey={tasksResetKey}
                sessionSelection={sessionSelection}
                openApprovalsSignal={openApprovalsSignal}
                onConnectionChange={setPageConnection}
                onSessionsSync={handleSessionsSync}
                onStatusSync={setStudioStatus}
                onNavigateSection={navigateSection}
                onSwitchToKernel={openKernelMode}
              />
            ) : (
              <KernelWorkspace lang={lang} onConnectionChange={setPageConnection} />
            )}
          </div>
          <div hidden={activeSection !== 'projects'}>
            <ProjectsWorkspace lang={lang} onConnectionChange={setPageConnection} onOpenSection={() => setActiveSection('projects')} />
          </div>
          <div hidden={activeSection !== 'library'}>
            <LibraryWorkspace lang={lang} onConnectionChange={setPageConnection} onOpenSession={openSessionFromHistory} />
          </div>
          <div hidden={activeSection !== 'skills'}>
            <SkillsWorkspace lang={lang} onConnectionChange={setPageConnection} />
          </div>
          <div hidden={activeSection !== 'connectors'}>
            <ConnectorsWorkspace lang={lang} onConnectionChange={setPageConnection} />
          </div>
          <div hidden={activeSection !== 'settings'}>
            <SettingsWorkspace lang={lang} onConnectionChange={setPageConnection} onOpenProjects={() => setActiveSection('projects')} />
          </div>
        </div>
      </main>
    </div>
  );
}

// Google authenticates the owner on the server; no OAuth/bearer token enters UI storage.
export default function App() {
  const [identity, setIdentity] = useState<'checking' | 'owner' | 'guest' | 'legacy' | 'error'>('checking');
  useEffect(() => {
    let active = true;
    fetch(authUrl('/session'), { cache: 'no-store', credentials: 'same-origin' })
      .then(async (response) => {
        if (response.status === 404) return 'legacy' as const; // Existing local-only gateway.
        if (!response.ok) throw new Error('Session unavailable');
        const state = (await response.json()) as { authenticated: boolean };
        return state.authenticated ? ('owner' as const) : ('guest' as const);
      })
      .then((state) => {
        if (active) setIdentity(state);
      })
      .catch(() => {
        if (active) setIdentity('error');
      });
    return () => {
      active = false;
    };
  }, []);
  if (identity === 'owner' || identity === 'legacy')
    return (
      <>
        {identity === 'owner' && (
          <button
            type="button"
            className="owner-signout-bar"
            onClick={() => {
              void requestJson(authUrl('/logout'), { method: 'POST' })
                .then(() => {
                  window.location.assign('/');
                })
                .catch(() => {
                  setIdentity('error');
                });
            }}
          >
            تسجيل الخروج · Sign out
          </button>
        )}
        <WorkspaceApp />
      </>
    );
  return (
    <main dir="rtl" style={{ padding: '3rem' }}>
      <h1>CELIA.SH 2027</h1>
      {identity === 'guest' ? (
        <a href={authUrl('/login')}>تسجيل دخول المالك بحساب Google · Owner sign in</a>
      ) : (
        <p>{identity === 'checking' ? 'جارٍ التحقق من الجلسة…' : 'تعذّر التحقق من الجلسة. أعد تحميل الصفحة.'}</p>
      )}
    </main>
  );
}
