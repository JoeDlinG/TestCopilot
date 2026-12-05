import { useI18n } from '../i18n'
import { PageContainer } from '../components/ui'
import DbcViewer from '../components/dbc/DbcViewer'

/**
 * DBC 数据库页面。
 *
 * The browsing logic lives in `components/dbc/DbcViewer` so the AI assistant
 * tab (issue #35) and this page can never drift apart — both render the same
 * file list, message list and signal detail.
 */
export default function Dbc() {
  const { t } = useI18n()
  return (
    <PageContainer title={t('dbc.title')} subtitle={t('dbc.subtitle')}>
      <DbcViewer />
    </PageContainer>
  )
}
