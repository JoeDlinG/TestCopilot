import { useEffect, useState } from 'react'
import {
  Card, Table, Button, Space, Tag, message, Typography, Modal, Form,
  Input, Select, Row, Col, Empty, Popconfirm, List
} from 'antd'
import { DataTable } from '../components/ui'
import {
  PlusOutlined, FileTextOutlined, DownloadOutlined,
  ReloadOutlined, EyeOutlined, FilePdfOutlined, FileExcelOutlined
} from '@ant-design/icons'
import { reportAPI, executionAPI } from '../services/api'
import { extractData, extractItems, handleApiError } from '../services/apiHelper'
import type { TestReport, ReportTemplate, TestExecution } from '../types'
import { useI18n } from '../i18n'

const { Title, Text } = Typography

export default function Reports() {
  const { t } = useI18n()
  const [reports, setReports] = useState<TestReport[]>([])
  const [templates, setTemplates] = useState<ReportTemplate[]>([])
  const [executions, setExecutions] = useState<TestExecution[]>([])
  const [loading, setLoading] = useState(false)
  const [modalVisible, setModalVisible] = useState(false)
  const [templateModalVisible, setTemplateModalVisible] = useState(false)
  const [form] = Form.useForm()
  const [templateForm] = Form.useForm()

  const loadData = async () => {
    setLoading(true)
    try {
      const [reportsRes, templatesRes, execsRes] = await Promise.all([
        reportAPI.list().catch(() => ({ data: { code: 0, data: [] } })),
        reportAPI.listTemplates().catch(() => ({ data: { code: 0, data: [] } })),
        executionAPI.list().catch(() => ({ data: { code: 0, data: { items: [] } } })),
      ])
      setReports(extractData(reportsRes, []))
      setTemplates(extractData(templatesRes, []))
      setExecutions(extractItems(execsRes))
    } catch (err) {
      handleApiError(err, t('msg.loadDataFailed'))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { loadData() }, [])

  const handleGenerate = async (values: any) => {
    try {
      // Map frontend form fields to backend API fields
      const payload = {
        title: values.name,
        execution_id: Array.isArray(values.execution_ids) ? values.execution_ids[0] : values.execution_ids,
        template_id: values.template_id,
        format: values.format || 'pdf',
        fields: values.fields ? (typeof values.fields === 'string' ? JSON.parse(values.fields) : values.fields) : {},
      }
      await reportAPI.generate(payload)
      message.success(t('msg.reportGenerated'))
      setModalVisible(false)
      form.resetFields()
      loadData()
    } catch (err) {
      handleApiError(err, t('msg.generateReportFailed'))
    }
  }

  const handleCreateTemplate = async (values: any) => {
    try {
      // Parse fields from JSON or comma-separated string
      let fields = values.fields
      if (typeof fields === 'string') {
        fields = fields.split(',').map((f: string) => ({
          name: f.trim(),
          label: f.trim(),
        }))
      }
      await reportAPI.createTemplate({ ...values, fields })
      message.success(t('msg.templateCreated'))
      setTemplateModalVisible(false)
      templateForm.resetFields()
      loadData()
    } catch (err) {
      handleApiError(err, t('msg.createTemplateFailed'))
    }
  }

  const formatIcon = (format: string) => {
    switch (format) {
      case 'pdf': return <FilePdfOutlined style={{ color: 'var(--app-fail)' }} />
      case 'csv': return <FileExcelOutlined style={{ color: 'var(--app-pass)' }} />
      default: return <FileTextOutlined />
    }
  }

  const reportColumns = [
    {
      title: t('col.reportName'),
      dataIndex: 'title',
      key: 'title',
      width: 240,
      render: (name: string, record: TestReport) => (
        <Space>
          {formatIcon(record.format)}
          {name}
        </Space>
      ),
    },
    {
      title: t('col.format'),
      dataIndex: 'format',
      key: 'format',
      width: 90,
      render: (f: string) => <Tag>{f.toUpperCase()}</Tag>,
    },
    {
      title: t('col.execCount'),
      dataIndex: 'execution_ids',
      key: 'execution_ids',
      width: 110,
      render: (ids: string[]) => ids?.length || 0,
    },
    {
      title: t('col.generatedAt'),
      dataIndex: 'created_at',
      key: 'created_at',
      width: 180,
      render: (t: string) => t ? new Date(t).toLocaleString('zh-CN') : '-',
    },
    {
      title: t('col.actions'),
      key: 'actions',
      width: 160,
      render: (_: any, record: TestReport) => (
        <Button
          size="small"
          icon={<DownloadOutlined />}
          disabled={!record.file_path}
          onClick={() => message.info(t('msg.downloadTodo'))}
        >{t('common.download')}</Button>
      ),
    },
  ]

  const templateColumns = [
    { title: t('col.templateName'), dataIndex: 'name', key: 'name' },
    { title: t('col.description'), dataIndex: 'description', key: 'description', ellipsis: true },
    {
      title: t('col.fieldCount'),
      dataIndex: 'fields',
      key: 'fields',
      width: 140,
      render: (fields: any[]) => fields?.length || 0,
    },
    {
      title: t('col.createdAt'),
      dataIndex: 'created_at',
      key: 'created_at',
      width: 180,
      render: (t: string) => t ? new Date(t).toLocaleString('zh-CN') : '-',
    },
  ]

  return (
    <div className="page-container">
      <div style={{ display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: 8, marginBottom: 16 }}>
        <Title level={3} style={{ margin: 0 }}>{t('page.reports')}</Title>
        <Space>
          <Button icon={<ReloadOutlined />} onClick={loadData}>{t('common.refresh')}</Button>
          <Button
            onClick={() => {
              setTemplateModalVisible(true)
              templateForm.resetFields()
            }}
          >{t('btn.createTemplate')}</Button>
          <Button
            type="primary"
            icon={<PlusOutlined />}
            onClick={() => {
              setModalVisible(true)
              form.resetFields()
            }}
          >{t('btn.generateReport')}</Button>
        </Space>
      </div>

      <Row gutter={[16, 16]}>
        <Col xs={24} lg={14}>
          <Card title={t('card.reportList')}>
            <DataTable
              columns={reportColumns}
              dataSource={reports}
              rowKey="id"
              loading={loading}
              pagination={{ pageSize: 10 }}
              locale={{ emptyText: <Empty description={t('msg.noReports')} /> }}
            />
          </Card>
        </Col>
        <Col xs={24} lg={10}>
          <Card title={t('card.reportTemplates')}>
            <DataTable
              columns={templateColumns}
              dataSource={templates}
              rowKey="id"
              loading={loading}
              pagination={false}
              locale={{ emptyText: <Empty description={t('msg.noTemplates')} /> }}
            />
          </Card>
        </Col>
      </Row>

      {/* Generate Report Modal */}
      <Modal
        title={t('btn.generateReport')}
        open={modalVisible}
        onCancel={() => setModalVisible(false)}
        onOk={() => form.submit()}
        width={560}
      >
        <Form form={form} layout="vertical" onFinish={handleGenerate}>
          <Form.Item name="name" label={t('col.reportName')} rules={[{ required: true }]}>
            <Input placeholder={t('ph.reportName')} />
          </Form.Item>
          <Form.Item name="execution_ids" label={t('ph.pickExecutions')} rules={[{ required: true }]}>
            <Select
              mode="multiple"
              placeholder={t('label.pickExecutions')}
              options={executions.map(e => ({
                label: `${e.id?.slice(0, 8)}... - ${e.status}`,
                value: e.id,
              }))}
            />
          </Form.Item>
          <Form.Item name="template_id" label={t('card.reportTemplates')}>
            <Select
              allowClear
              placeholder={t('label.templateOptional')}
              options={templates.map(t => ({ label: t.name, value: t.id }))}
            />
          </Form.Item>
          <Form.Item name="format" label={t('label.outputFormat')} initialValue="pdf">
            <Select
              options={[
                { label: 'PDF', value: 'pdf' },
                { label: 'HTML', value: 'html' },
                { label: 'CSV', value: 'csv' },
                { label: 'DOCX', value: 'docx' },
              ]}
            />
          </Form.Item>
          <Form.Item name="fields" label={t('label.customJson')}>
            <Input.TextArea
              rows={3}
              placeholder='{"tester": "", "test_env": "", "remarks": ""}'
            />
          </Form.Item>
        </Form>
      </Modal>

      {/* Create Template Modal */}
      <Modal
        title={t('dlg.newTemplate')}
        open={templateModalVisible}
        onCancel={() => setTemplateModalVisible(false)}
        onOk={() => templateForm.submit()}
        width={560}
      >
        <Form form={templateForm} layout="vertical" onFinish={handleCreateTemplate}>
          <Form.Item name="name" label={t('col.templateName')} rules={[{ required: true }]}>
            <Input placeholder={t('ph.templateName')} />
          </Form.Item>
          <Form.Item name="description" label={t('col.description')}>
            <Input.TextArea rows={2} placeholder={t('label.templateDesc')} />
          </Form.Item>
          <Form.Item name="fields" label={t('label.fieldsComma')} rules={[{ required: true }]}>
            <Input placeholder={t('ph.reportFields')} />
          </Form.Item>
          <Form.Item name="template_content" label={t('label.jinjaBody')}>
            <Input.TextArea rows={6} placeholder="<h1>{{ report_title }}</h1>..." />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  )
}
