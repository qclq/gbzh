import { createApp } from 'vue'
import { ElAlert, ElButton, ElDialog, ElForm, ElFormItem, ElIcon, ElInput, ElOption, ElSelect } from 'element-plus'
import 'element-plus/es/components/alert/style/css'
import 'element-plus/es/components/button/style/css'
import 'element-plus/es/components/dialog/style/css'
import 'element-plus/es/components/form/style/css'
import 'element-plus/es/components/form-item/style/css'
import 'element-plus/es/components/icon/style/css'
import 'element-plus/es/components/input/style/css'
import 'element-plus/es/components/select/style/css'
import 'element-plus/es/components/message/style/css'
import 'element-plus/es/components/message-box/style/css'

import App from './App.vue'
import { applyTheme } from './theme'
import './style.css'

applyTheme()
const app = createApp(App)
for (const component of [ElAlert, ElButton, ElDialog, ElForm, ElFormItem, ElIcon, ElInput, ElOption, ElSelect]) {
  app.component(component.name, component)
}
app.mount('#app')
