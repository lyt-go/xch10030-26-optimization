import { createRouter, createWebHistory } from 'vue-router'

import Overview from '@/views/Overview.vue'
import RestoreDashboard from '@/views/RestoreDashboard.vue'
import WorkbenchView from '@/views/WorkbenchView.vue'
import InsuranceReconcileView from '@/views/InsuranceReconcileView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'overview', component: Overview },
    { path: '/dashboard', name: 'dashboard', component: RestoreDashboard },
    { path: '/insurance-reconcile', name: 'insurance-reconcile', component: InsuranceReconcileView },
    { path: '/:moduleKey', name: 'module', component: WorkbenchView, props: true },
  ],
})

export default router
