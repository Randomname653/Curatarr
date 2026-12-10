import { hideVoiceIntro, pickVoiceIntro } from './tone.js';
import { _setNotifPref, cleanupOrphans, clearIntegrationSecret, decideModelUpdate, evaluateModelUpdate, jumpIntegrationArea, loadDepsStatus, loadIntegrations, loadModelUpdates, loadNotificationPreferences, openModelUpdates, openSettingsPane, reattributeHistory, rebuildModels, rerunModelCompare, saveIntegrations, setCuratorVoice, setUiLanguage, showJellyfinWebhook, showSettingsAccount, startModelCompare, switchIntegrationSetting, testIntegration } from './settings.js';
import { applyBenchValues, onAdviceModelChange, onAdviceSizeChange, runSpeedCheck } from './host_advice.js';
import { addArrItem, addBacklogArtist, debouncedAddSearch, goToLibrarySettings, loadArrPage, openLibraryItem, reEnrich, renderSpotifyBacklog, renderSynopsisBrowser, setArrTab, setBacklogNotAddedOnly, setBacklogOnlyResolved, setBrowserFilter, setBrowserSearch, setBrowserSort, onBrowserSort, onBrowserFilter, onBrowserSearch, onBacklogOnlyResolved, onBacklogNotAddedOnly, wishArtist, renderWanted, removeWish, sendWantedToSoulSync } from './arr.js';
import { _syncDelPosterVisual, approveDelete, bulkDelete, toggleWhy, delClearSelection, delToggleAll, loadDeletions, loadMoreDeletions, onFixMatch, onReevaluateDeletion, rejectDelete, reloadDeletions, startArrPreEnrich, toggleDelSelect, toggleRecentOnly, updateDelBulkCount, onRecentOnlyChange, onDelCheckbox, blurOnCtrlEnter, deleteReturned, keepReturned, dismissReturned, onDelSortChange } from './deletions.js';
import { auditRequeueEnrichments, computeTaste, loadMusicStatus, omdbBackfill, startEnrichForce, startEnrichNew, startMusicPipeline, stopMusicPipeline } from './music.js';
import { submitSetupCode, setupCodeKey, useOllama, hideOnboarding, onSetupCuratorChange, jellyfinConnectAgain, logout, logoutHere, pickPlexServer, plexConnectAgain, refreshModelRecs, renderSetupStep, retryOnboardingStep, saveOnboardingLibraries, saveOnboardingVoice, setupModelChanged, setupNav, toggleOllamaEdit, loadSetupPrograms, setupServerKind, startOnboardingSync, startPlexConnect, testConn, togglePitcherWrap, toggleService } from './setup.js';
import { activityTabKey, cancelTask, loadScheduled, loadTaskHistory, reloadPage, runScheduledJob, setHistoryFilter, showActivityTab, showNoopRuns, toggleHideNoop } from './activity.js';
import { checkMappingCoverage, closeKbDrilldown, kbDismissFinding, kbFixMatch, kbIgnore, kbRetry, kbUnignore, loadCacheInventory, loadEnrichStatus, loadKbAttention, loadKbItems, loadMappingStats, loadProfiles, runMaintenance, showKbTab, startBackfill, startSprint, stopBackfill, stopSprint } from './kb.js';
import { checkOrphans, loadLibraryConfig, saveLibraries, searchOnEnter } from './libraries.js';
import { _errMsg, activeDialog, closeMenus, syncTabRoles, tabRowKey, closeModal, toggleMenu, keyActivate, hideOnError, onPageLoad, posterLoaded, toast, trapFocus } from './ui.js';
import { condensePrinciples, downscaleDone, liftProtection, loadDownscale, loadJudgeProtections, loadPrinciples, loadRedundancy, loadUpgrades, setPrinciple, shutdownServer, curationSection, checkUncensored } from './curation.js';
import { answerFollowup, askTonight, replyToCurator, skipCurator, correctChatAnchor, explainFollowup, hideMoment, hideTonight, momentPlaylist, titleKeep, titleWatchlist, tonightNext, tonightWatchlist, deleteFromDiscussion, discussLastPlayed, exitDiscussion, fillPrompt, handleKey, hideFollowup, jumpLatest, newChat, onApplyOrphanRepair, onDiscussDeletion, onDiscussRec, saveComment, sendMessage, useStarter } from './chat.js';
import { answerEmbeddingSwitch, answerPitcherSwitch, answerSummariserSwitch, discussPrinciple, laterWrapupFromBell, loadUnreadMessages, measureSummariser, openHealth, openPlexLibraries, playWrapupFromBell, rebuildFromBell, renderHealth, retryJobFromBell, toggleMsgPanel } from './notifications.js';
import { jellyfinConnectStart, jellyfinPasswordConnect, jellyfinPick, jellyfinShowPassword } from './jellyfin_connect.js';
import { loadMediaServer, mediaServerCheck, mediaServerForget, mediaServerReconnect, mediaServerSwitch, mediaServerUndo } from './media_switch.js';
import { finishSetup, handleSpotifyDrop, runSpotifyImport, uploadSpotify, dropzoneOver, dropzoneLeave, openSpotifyPicker, onSpotifyFile } from './spotify_import.js';
import { loadArrProfiles, loadLibrarySettings, saveArrConfig, saveArrDefaults, testArr } from './library_settings.js';
import { loadHistoryStatus, recomputeTaste, showTasteTab, syncHistory } from './history.js';
import { loadReclassify, moveReclassify, rcClearSelection, rcPickUncertain, rcToggleSection, updateReclassifyCount } from './reclassify.js';
import { hideYearAgo, loadRecs, onAddRecToArr, onWishRec, regenerateRecs, reloadRecs, searchLibrary, setRecLane, discussRecCard } from './recs.js';
import { renderLedger } from './report.js';
import { answerWrapupStory, closeWrapupStory, nextWrapupSlide, prevWrapupSlide, shareWrapupSlide, toggleWrapupSound } from './wrapup_story.js';
import { answerWrapupQuiz, askWrapup, discussWrapupChapter, discussWrapupHook, generateWrapup, loadWrapup, openWrapupPeriod, pushWrapupPlaylist, storyWrapupAsk, storyWrapupPlaylist, setWrapupLayout, setWrapupPeriod, setWrapupScope, setWrapupYear, shareWrapup, shareWrapupTile, playWrapupStory, setWrapupSeason, toggleMilestoneKind, toggleWrapupHousehold, toggleWrapupQuotes, toggleWrapupSnapshot } from './wrapup.js';
import { loadSwipe, swipeCategory, swipeExact, swipeNextDeck, swipeReact, swipeStars, swipeUndo } from './swipe.js';
import { loadUsers, toggleUser, deleteUserData, loadProfilesOnEnter } from './admin.js';
import { pickerFreePin, pickerPin, pickerReject, removeFixMatch, freePinOnEnter } from './picker.js';
import { routeFromHash, toggleMobileSidebar, toggleSidebar, topbarSearch, showLibrariesForce, goToView } from './nav.js';
import { copyPlexCode, jellyfinPasswordLogin, prepareLogin, setUser, showApp, startJellyfinQuickConnect, startPlexLogin } from './auth.js';
import { SESSION_ENDED_KEY, api } from './api.js';
import { state } from './state.js';
import { initMobile, installApp, setHapticLevel, toggleTopbarSearch } from './mobile.js';
import { copyUpdateCmd, showCredits, showUpdateInfo } from './version.js';
import { loadNodes, nodeHelpNow, saveNodeHours, saveNodeName, setNodeEnrich, updateNode } from './nodes.js';
import { clearNetflixFiles, handleNetflixDrop, onNetflixFile, openNetflixPicker, runNetflixImport } from './netflix_import.js';
import { answerGameQuestion } from './game.js';
import { applyIconStyle, setIconStyle } from './brand.js';
import { t } from './i18n.js';
import { loadShokoUnmatched, shokoLink, shokoOpenLink, shokoSearch, shokoSearchOnEnter, shokoSkip, shokoUnpin } from './shoko.js';

export function init() {
initMobile();
applyIconStyle();
document.addEventListener('keydown', (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
    e.preventDefault();
    document.getElementById('topbar-search')?.focus();
  }
});
if (localStorage.getItem('curatarr_sidebar_collapsed') === '1') {
  document.getElementById('sidebar').classList.add('collapsed');
  document.getElementById('sb-collapse-toggle').title = t('nav.expand_title');
}
onPageLoad(async () => {
  // Check if setup is needed. A failed check is NOT a first run: it used to
  // fall back to {first_run:true}, so a server mid-restart or a 500 showed a
  // configured install the Setup wizard, whose Finish rewrites the config.
  let status;
  try {
    status = await api('/api/setup/status');
  } catch (e) {
    toast(t('boot.unreachable', {error: _errMsg(e)}), 'danger', {sticky: true});
    status = {first_run: false};
  }
  if (status.first_run) {
    state.setupStatus = status;
    renderSetupStep(0);
    return;
  }
  document.getElementById('setup-overlay').classList.add('hidden');

  if (state.token) {
    try {
      const r = await api('/api/auth/status');
      if (r.authenticated) { setUser(r); showApp(); return; }
    } catch (e) {
      // Only a genuine rejection (401/403) means the token itself is bad.
      // Anything else here (500, server mid-reload, network hiccup) used to
      // wipe a perfectly valid session and force a full Plex re-login for a
      // failure that had nothing to do with the token — now it just shows
      // the login screen for this load; the stored token survives so the
      // next successful check logs the user back in without Plex again.
      if (e.status === 401 || e.status === 403) {
        state.token = ''; localStorage.removeItem('curatarr_token');
      }
    }
  }
  await prepareLogin();
  document.getElementById('auth-overlay').classList.remove('hidden');
  // api.sessionEnded() reloads into this screen; say why, once.
  let ended = null;
  try { ended = sessionStorage.getItem(SESSION_ENDED_KEY); sessionStorage.removeItem(SESSION_ENDED_KEY); } catch {}
  if (ended) toast(t('boot.session_ended', {why: ended}), 'amber', {sticky: true});
});
// Back/Forward and sidebar links: the hash names the view (nav.routeFromHash).
window.addEventListener('hashchange', () => routeFromHash());
// A Plex sign-in completes in the tab that started it, but plex.tv sends
// its own tab back here, and on a phone that is the tab the user sees: it
// showed the login again. Another tab storing a token while
// this one is signed out = signed in now; a token refresh while signed in
// changes nothing here.
window.addEventListener('storage', ev => {
  if (ev.key === 'curatarr_token' && ev.newValue && !state.token) location.reload();
});
document.addEventListener('keydown', ev => {
  if (ev.key === 'Tab') { trapFocus(ev, activeDialog()); return; }
  tabRowKey(ev);
  if (ev.key !== 'Escape') return;
  const menu = document.querySelector('.menu.open');
  if (menu) {   // innermost layer first; focus back on its button
    closeMenus(menu);
    menu.querySelector('[aria-haspopup]')?.focus();
    return;
  }
  if (state._modal) closeModal();
});
// Tab rows render when their view loads, often after an API call: the roles
// follow every change of the page's tab rows (new rows, a moved .active),
// batched to one sync per burst. A click hook and hashchange missed rows
// drawn by code (found in a UI review).
let _tabSync = null;
if (typeof MutationObserver !== 'undefined') {
  new MutationObserver(muts => {
    if (_tabSync || !muts.some(m => m.target.closest?.('.cat-tabs, .arr-tabs')
        || [...(m.addedNodes || [])].some(n => n.querySelector?.('.cat-tabs, .arr-tabs')))) return;
    _tabSync = setTimeout(() => { _tabSync = null; syncTabRoles(); }, 50);
  }).observe(document.body, {subtree: true, childList: true, attributes: true, attributeFilter: ['class']});
}
syncTabRoles();   // the static rows (Knowledge Base, Settings) before any change
document.addEventListener('click', ev => {
  const inMenu = ev.target.closest('.menu');
  if (ev.target.closest('.menu-item')) { if (inMenu) closeMenus(inMenu); return; }
  if (!inMenu) closeMenus();
});
}


const actions = {
  loadShokoUnmatched,
  shokoLink,
  shokoOpenLink,
  shokoSearch,
  shokoSearchOnEnter,
  shokoSkip,
  shokoUnpin,
  _setNotifPref,
  addArrItem,
  addBacklogArtist,
  answerGameQuestion,
  approveDelete,
  auditRequeueEnrichments,
  blurOnCtrlEnter,
  bulkDelete,
  cancelTask,
  checkUncensored,
  checkMappingCoverage,
  checkOrphans,
  cleanupOrphans,
  clearIntegrationSecret,
  closeKbDrilldown,
  closeModal,
  copyPlexCode,
  computeTaste,
  condensePrinciples,
  correctChatAnchor,
  curationSection,
  debouncedAddSearch,
  delClearSelection,
  deleteReturned,
  delToggleAll,
  deleteFromDiscussion,
  discussLastPlayed,
  discussPrinciple,
  discussRecCard,
  downscaleDone,
  dropzoneLeave,
  dropzoneOver,
  exitDiscussion,
  fillPrompt,
  answerFollowup,
  explainFollowup,
  hideTonight,
  hideMoment,
  hideVoiceIntro,
  pickVoiceIntro,
  momentPlaylist,
  openWrapupPeriod,
  toggleService,
  titleKeep,
  titleWatchlist,
  askTonight,
  tonightNext,
  tonightWatchlist,
  hideFollowup,
  finishSetup,
  freePinOnEnter,
  goToLibrarySettings,
  goToView,
  handleKey,
  handleSpotifyDrop,
  handleNetflixDrop,
  onNetflixFile,
  openNetflixPicker,
  runNetflixImport,
  clearNetflixFiles,
  hideOnError,
  posterLoaded,
  jellyfinPasswordLogin,
  jumpLatest,
  hideOnboarding,
  installApp,
  kbDismissFinding,
  kbFixMatch,
  kbIgnore,
  kbRetry,
  kbUnignore,
  keepReturned,
  dismissReturned,
  keyActivate,
  liftProtection,
  loadArrPage,
  loadArrProfiles,
  loadCacheInventory,
  loadDeletions,
  loadMoreDeletions,
  loadDepsStatus,
  loadModelUpdates,
  loadNodes,
  openModelUpdates,
  saveNodeName,
  setNodeEnrich,
  saveNodeHours,
  nodeHelpNow,
  setHapticLevel,
  setIconStyle,
  setCuratorVoice,
  setUiLanguage,
  startModelCompare,
  rerunModelCompare,
  decideModelUpdate,
  evaluateModelUpdate,
  loadEnrichStatus,
  loadHistoryStatus,
  loadIntegrations,
  jumpIntegrationArea,
  loadKbAttention,
  loadKbItems,
  loadLibraryConfig,
  loadLibrarySettings,
  loadMappingStats,
  loadMusicStatus,
  loadNotificationPreferences,
  loadProfiles,
  loadProfilesOnEnter,
  loadReclassify,
  loadRecs,
  loadSwipe,
  swipeCategory,
  swipeExact,
  swipeNextDeck,
  swipeReact,
  swipeStars,
  swipeUndo,
  renderLedger,
  loadWrapup,
  answerWrapupQuiz,
  askWrapup,
  discussWrapupChapter,
  discussWrapupHook,
  generateWrapup,
  pushWrapupPlaylist,
  toggleWrapupQuotes,
  toggleWrapupHousehold,
  toggleMilestoneKind,
  setWrapupSeason,
  playWrapupStory,
  answerWrapupStory,
  closeWrapupStory,
  nextWrapupSlide,
  prevWrapupSlide,
  shareWrapupSlide,
  toggleWrapupSound,
  setWrapupLayout,
  setWrapupPeriod,
  setWrapupScope,
  setWrapupYear,
  shareWrapup,
  storyWrapupAsk,
  storyWrapupPlaylist,
  shareWrapupTile,
  toggleWrapupSnapshot,
  loadTaskHistory,
  loadUsers,
  logout,
  logoutHere,
  moveReclassify,
  newChat,
  omdbBackfill,
  onAddRecToArr,
  onWishRec,
  onApplyOrphanRepair,
  onBacklogNotAddedOnly,
  onBacklogOnlyResolved,
  onBrowserFilter,
  onBrowserSearch,
  onBrowserSort,
  onDelCheckbox,
  onDelSortChange,
  onDiscussDeletion,
  onDiscussRec,
  onFixMatch,
  onRecentOnlyChange,
  onReevaluateDeletion,
  onSpotifyFile,
  openSettingsPane,
  openSpotifyPicker,
  pickerFreePin,
  pickerPin,
  pickerReject,
  rcClearSelection,
  rcPickUncertain,
  rcToggleSection,
  reEnrich,
  reattributeHistory,
  rebuildModels,
  applyBenchValues,
  runSpeedCheck,
  onAdviceModelChange,
  onAdviceSizeChange,
  recomputeTaste,
  refreshModelRecs,
  onSetupCuratorChange,
  regenerateRecs,
  hideYearAgo,
  rejectDelete,
  reloadDeletions,
  reloadPage,
  reloadRecs,
  removeFixMatch,
  removeWish,
  renderSpotifyBacklog,
  renderSynopsisBrowser,
  openLibraryItem,
  renderWanted,
  sendWantedToSoulSync,
  replyToCurator,
  renderHealth,
  openHealth,
  openPlexLibraries,
  retryJobFromBell,
  answerEmbeddingSwitch,
  answerPitcherSwitch,
  rebuildFromBell,
  answerSummariserSwitch,
  measureSummariser,
  playWrapupFromBell,
  laterWrapupFromBell,
  retryOnboardingStep,
  runMaintenance,
  runSpotifyImport,
  saveArrConfig,
  saveArrDefaults,
  saveComment,
  saveIntegrations,
  saveLibraries,
  saveOnboardingLibraries,
  saveOnboardingVoice,
  searchLibrary,
  searchOnEnter,
  sendMessage,
  setArrTab,
  setPrinciple,
  setRecLane,
  setupNav,
  setupModelChanged,
  submitSetupCode,
  setupCodeKey,
  useOllama,
  toggleOllamaEdit,
  loadSetupPrograms,
  startPlexConnect,
  plexConnectAgain,
  pickPlexServer,
  setupServerKind,
  jellyfinConnectAgain,
  jellyfinConnectStart,
  jellyfinPasswordConnect,
  jellyfinPick,
  jellyfinShowPassword,
  loadMediaServer,
  mediaServerCheck,
  mediaServerForget,
  mediaServerReconnect,
  mediaServerSwitch,
  mediaServerUndo,
  showKbTab,
  showJellyfinWebhook,
  showLibrariesForce,
  showSettingsAccount,
  showTasteTab,
  copyUpdateCmd,
  showCredits,
  showUpdateInfo,
  shutdownServer,
  skipCurator,
  startArrPreEnrich,
  startBackfill,
  startEnrichForce,
  startEnrichNew,
  startMusicPipeline,
  startOnboardingSync,
  startJellyfinQuickConnect,
  startPlexLogin,
  startSprint,
  stopBackfill,
  stopMusicPipeline,
  stopSprint,
  syncHistory,
  testArr,
  testConn,
  testIntegration,
  switchIntegrationSetting,
  toggleDelSelect,
  toggleMenu,
  toggleMobileSidebar,
  toggleMsgPanel,
  loadUnreadMessages,
  togglePitcherWrap,
  toggleSidebar,
  toggleTopbarSearch,
  toggleUser,
  deleteUserData,
  toggleWhy,
  topbarSearch,
  updateNode,
  updateReclassifyCount,
  useStarter,
  wishArtist,
  activityTabKey,
  loadScheduled,
  runScheduledJob,
  setHistoryFilter,
  showActivityTab,
  showNoopRuns,
  toggleHideNoop,
};

function dispatchAction(el, nameAttr, e) {
  if (!el) return;
  const name = el.getAttribute(nameAttr);
  if (!name) return;

  if (!actions[name]) {
    console.error(`Unknown action: ${name}`, el);
    return;
  }

  // Click arguments live in data-args; a data-on-<event> handler reads its own
  // data-args-<event> first (one element, several handlers, each with its own
  // arguments) and falls back to data-args, which hand-written markup uses.
  const own = nameAttr === 'data-action' ? null : el.getAttribute(nameAttr.replace('data-on-', 'data-args-'));
  const argsAttr = own ?? el.getAttribute('data-args');
  let args = [];
  if (argsAttr) {
    try {
      args = JSON.parse(argsAttr).map(arg => {
        if (arg === '$el') return el;
        if (arg === '$event') return e;
        return arg;
      });
    } catch (err) {
      console.error(`Invalid data-args on ${name}:`, argsAttr, err);
    }
  }

  actions[name](...args);
}

document.addEventListener('click', e => {
  const el = e.target.closest('[data-action]');
  if (el) dispatchAction(el, 'data-action', e);
});

['change', 'input', 'keydown', 'submit', 'drop', 'dragover', 'dragleave'].forEach(evt => {
  document.addEventListener(evt, e => {
    const el = e.target.closest(`[data-on-${evt}]`);
    if (el) dispatchAction(el, `data-on-${evt}`, e);
  });
});

['toggle', 'blur', 'error', 'load'].forEach(evt => {
  document.addEventListener(evt, e => {
    // toggle, blur, error and load do not bubble: listen in the capture phase at the
    // document and resolve the element from the event target as usual.
    // Not delegated: each fires on the element itself, so only that element's
    // own handler runs — a <details> nested in a data-on-toggle section (a
    // protection's "Why it's protected") must not re-load the section.
    const target = e.target;
    if (target && target.matches && target.matches(`[data-on-${evt}]`)) dispatchAction(target, `data-on-${evt}`, e);
  }, true);
});

init();
