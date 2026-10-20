/* Dashboard list view (CONTRACTS.md §40.1 /dashboards): the workbook list
 * component over kind="dashboard" containers. */
import { ContainerList } from "../workbooks/WorkbookList";

export default function DashboardList() {
  return <ContainerList kind="dashboard" />;
}
